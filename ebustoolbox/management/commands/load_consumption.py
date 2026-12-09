"""
Load the consumption tables of the default vehicle types.

The tables (``<length>m_consumption_ji2022_bvg.csv``) are the Ji et al. (2022) regression of
``eflips.model.ConsumptionLut.table_generator`` for the default types' empty and allowed mass
(13 000 and 19 000 kg per 12 m), scaled over temperature and speed to the measured consumption of
BVG's Solaris Urbino 18 fleet. They were generated with ``calibrated_table`` of eflips-x
(``eflips/x/steps/modifiers/consumption_luts.py``, table ``JI2022_BVG_GN``, eflips-x 2.0.0a44,
eflips-model 11.4.2) and thinned to the level of loading 0, 0.5 and 1 (consumption is nearly
linear in the load, max. deviation 0.4 %) to keep SimBA's lookup fast. They replace the earlier
example tables, whose heating energy grew with speed and overstated the winter consumption of the
12 m and 18 m buses about fourfold.

The default types with a diesel auxiliary heater (``*_Zusatzheizung``) get
``<length>m_consumption_ji2022_bvg_diesel_heating.csv``: the same tables without the electric
heating. The Ji model's air conditioning term is ``k * trip minutes`` with ``k = 0.11`` kWh/min
(6.6 kW) below 20 °C (heating) and ``0.053`` kWh/min from 20 °C on (cooling); per kilometre that
is ``0.11 * 60 / mean_speed_kmh``. It was subtracted from the uncalibrated table below 20 °C before
the calibration, and the calibration kept the ratio field of the plain tables
(``reference_ratio``): the BVG measurements include electric heating, so the ratio scales the
heating like the rest of the consumption, and the diesel tables lose the heating share the plain
tables contain (ratio times 6.6 kW over the speed, e.g. 0.57 kWh/km at 18 km/h and -10 °C).
Recomputing the ratio against a table without heating would put the measured heating back in.
From 20 °C on (grid points 22 °C and up) both tables are equal, cooling stays electric. Since the
grid has 16 °C and 22 °C, the diesel table is also lower between them, e.g. at 20 °C by a third
of its 16 °C difference. Steps, with eflips-x at commit 7e72920 (2.0.0a44), eflips-model 11.4.2,
numpy 2.5.4, scipy 1.18.1 and pandas 2.3.3, for ``empty = 13 000 * length / 12`` and
``allowed = 19 000 * length / 12``:

1. ``table = _ji_table(empty, allowed)``; subtract ``0.11 * 60 / mean_speed_kmh`` where
   ``t_amb < 20``;
2. ``factors = reference_ratio()[0](t_amb, mean_speed_kmh)``, ``consumption =
   apply_factors(points, values, factors)`` (as in ``calibrated_table``);
3. keep the level of loading 0, 0.5 and 1, round the consumption to 4 decimals and sort by
   incline, t_amb, level_of_loading and mean_speed_kmh.

The same steps without step 1's subtraction reproduce the plain tables byte for byte.
"""

from django.core.management.base import BaseCommand
from core.deepcopy import reset_postgres_auto_increments
from ebustoolbox.default_scenario import get_default_scenario
from ebustoolbox.models import Consumption, VehicleType, VehicleClass, Scenario, DefaultScenario
import pandas as pd
from pathlib import Path


class Command(BaseCommand):
    help = "Load Consumption tables and connect them with default Vehicle Types"

    def handle(self, *args, **kwargs):
        reset_postgres_auto_increments(apps=[Scenario._meta.app_label])
        scenario = get_default_scenario(DefaultScenario, Scenario).scenario
        examples_dir = Path(__file__).resolve().parents[2] / "static/ebustoolbox/examples"
        consumption_paths = {
            (length, diesel_heating): examples_dir
            / f"{length}m_consumption_ji2022_bvg{'_diesel_heating' if diesel_heating else ''}.csv"
            for length in (7, 10, 12, 18)
            for diesel_heating in (False, True)
        }
        default_vts = VehicleType.objects.filter(scenario=scenario)
        for (length, diesel_heating), path in consumption_paths.items():
            # Types with a diesel auxiliary heater are named "<name>_Zusatzheizung", the vehicles
            # view tells them apart the same way
            vts = default_vts.filter(length=length)
            if diesel_heating:
                vts = vts.filter(name__icontains="zusatzheizung")
            else:
                vts = vts.exclude(name__icontains="zusatzheizung")
            dataframe = pd.read_csv(path)
            for vt in vts:
                vehicle_class = VehicleClass.objects.filter(
                    vehicle_types=vt,
                )
                if vehicle_class.exists():
                    assert vehicle_class.count() == 1
                    vehicle_class = vehicle_class.first()
                else:
                    vehicle_class = VehicleClass(
                        scenario=scenario,
                        name=f"Consumption Vehicle Class for default vehicle {vt.name} {vt.id}",
                    )
                    vehicle_class.save()
                    vehicle_class.vehicle_types.add(vt)
                # Delete old consumptions which might point to the default vehicles
                Consumption.objects.filter(vehicle_class=vehicle_class).delete()
                consumption = Consumption.from_df(
                    dataframe,
                    name=f"Default Consumption {length}m for default vehicle {vt.name} with id {vt.id}",
                )
                consumption.scenario = scenario
                consumption.vehicle_class = vehicle_class
                consumption.save()
