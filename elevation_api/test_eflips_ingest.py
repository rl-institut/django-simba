"""The elevation API as eflips-ingest's importers query it (``SIMBA_ELEVATION_URL``)."""

import os
from unittest import mock

from django.conf import settings
from django.test import LiveServerTestCase, override_settings
from eflips.ingest.util import SIMBA_MAX_LOCATIONS_PER_REQUEST, get_altitudes_simba


def fake_elevation(lats, longs):
    """Stands in for the raster lookup: 0 with an error for the first point (the API's
    "no elevation found"), 30 m + latitude for all others."""
    elevations = [0.0] + [30.0 + lat for lat in lats[1:]]
    errors = ["No elevation found"] + [None] * (len(lats) - 1)
    return elevations, errors


# The live server speaks plain HTTP. Without DJANGO_LOCAL_DEVELOPMENT (as in CI) the production
# default SECURE_SSL_REDIRECT would redirect every request to https, which it cannot answer.
@override_settings(SECURE_SSL_REDIRECT=False)
class EflipsIngestElevationClientTest(LiveServerTestCase):
    def test_get_altitudes_simba(self):
        # More points than fit into one request, so that eflips-ingest sends two
        latlons = [
            (52.0 + i / 1000, 13.0 + i / 1000) for i in range(SIMBA_MAX_LOCATIONS_PER_REQUEST + 50)
        ]
        url = f"{self.live_server_url}/elevation_api/{settings.DJANGO_ELEVATION_TOKEN}"
        with (
            mock.patch.dict(os.environ, {"SIMBA_ELEVATION_URL": url}),
            mock.patch(
                "elevation_api.views.get_elevation", side_effect=fake_elevation
            ) as get_elevation,
        ):
            altitudes = get_altitudes_simba(latlons)

        self.assertEqual(get_elevation.call_count, 2)
        self.assertEqual(len(altitudes), len(latlons))
        # Each request starts with a point the server has no elevation for
        self.assertIsNone(altitudes[0])
        self.assertIsNone(altitudes[SIMBA_MAX_LOCATIONS_PER_REQUEST])
        self.assertAlmostEqual(altitudes[1], 30.0 + latlons[1][0], places=5)
        self.assertAlmostEqual(altitudes[-1], 30.0 + latlons[-1][0], places=5)
