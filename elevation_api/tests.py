import io
import tempfile
import zipfile
from unittest import mock

import requests
from django.contrib.gis.gdal import SpatialReference
from django.test import TestCase, override_settings

from elevation_api import api
from elevation_api.models import Elevation

# Constant elevation of the synthetic test raster
ELEVATION = 42.0
# Berlin, which lies inside the synthetic raster
LAT, LON = 52.5219, 13.4132


def make_gridascii_zip() -> bytes:
    """Create a small DGM200-like gridascii zip in UTM32 (EPSG:25832) around Berlin"""
    ncols = nrows = 40
    header = (
        f"ncols {ncols}\nnrows {nrows}\nxllcorner 780000\nyllcorner 5810000\n"
        "cellsize 1000\nNODATA_value -9999\n"
    )
    rows = "\n".join(" ".join([str(ELEVATION)] * ncols) for _ in range(nrows))
    prj = SpatialReference(25832).wkt
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("dgm200.utm32s.gridascii/dgm200/dgm200_utm32s.asc", header + rows + "\n")
        zf.writestr("dgm200.utm32s.gridascii/dgm200/dgm200_utm32s.prj", prj)
    return buffer.getvalue()


def mock_response(content: bytes = b"", status_code: int = 200) -> mock.Mock:
    response = mock.Mock(content=content, status_code=status_code)
    if status_code != 200:
        response.raise_for_status.side_effect = requests.HTTPError(f"{status_code} Error")
    return response


class TestElevationSources(TestCase):
    def setUp(self):
        # The raster is cached in a module global. Reset it to simulate a fresh process.
        api.german_raster = None
        self.addCleanup(setattr, api, "german_raster", None)
        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media_root.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)

    @mock.patch("elevation_api.api.requests.get")
    def test_failed_download_leaves_no_elevation(self, get):
        get.return_value = mock_response(status_code=404)
        with self.assertRaises(requests.HTTPError):
            api.get_and_set_sources()
        self.assertFalse(Elevation.objects.exists())

    @mock.patch("elevation_api.api.requests.get")
    def test_first_import_returns_wgs84_raster(self, get):
        """The first lookup after downloading must already use the transformed raster"""
        get.return_value = mock_response(make_gridascii_zip())
        raster = api.get_and_set_sources()
        self.assertEqual(raster.srid, 4326)
        elevations, errors = api.get_elevation([LAT], [LON])
        self.assertEqual(errors, [None])
        self.assertAlmostEqual(elevations[0], ELEVATION, places=3)

    @mock.patch("elevation_api.api.requests.get")
    def test_elevation_without_raster_is_replaced(self, get):
        Elevation.objects.create(name="Germany")
        get.return_value = mock_response(make_gridascii_zip())
        api.get_and_set_sources()
        self.assertEqual(Elevation.objects.count(), 1)
        self.assertIsNotNone(Elevation.objects.get().raster)

    @mock.patch("elevation_api.api.requests.get")
    def test_stored_raster_is_reused(self, get):
        get.return_value = mock_response(make_gridascii_zip())
        api.get_and_set_sources()
        # Simulate a new process: the stored raster is used without downloading again
        api.german_raster = None
        get.reset_mock()
        elevations, errors = api.get_elevation([LAT], [LON])
        get.assert_not_called()
        self.assertEqual(errors, [None])
        self.assertAlmostEqual(elevations[0], ELEVATION, places=3)

    @mock.patch("elevation_api.api.requests.get")
    def test_coordinates_outside_raster_have_no_elevation(self, get):
        """Points just outside the raster return an error instead of a value read from the opposite edge"""
        get.return_value = mock_response(make_gridascii_zip())
        raster = api.get_and_set_sources()
        gt, width, height = raster.geotransform, raster.width, raster.height
        # A few pixels beyond each edge. West and north give negative indices, which numpy would wrap around.
        pixels = [
            (-5, height / 2),
            (width / 2, -5),
            (width + 5, height / 2),
            (width / 2, height + 5),
        ]
        lons, lats = zip(*(api.pixelToMap(gt, pixel) for pixel in pixels))
        elevations, errors = api.get_elevation([LAT, *lats], [LON, *lons])
        self.assertAlmostEqual(elevations[0], ELEVATION, places=3)
        self.assertIsNone(errors[0])
        self.assertEqual(elevations[1:], [0] * len(pixels))
        self.assertTrue(all(error is not None for error in errors[1:]))
