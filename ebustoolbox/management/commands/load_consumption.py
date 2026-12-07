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
            length: examples_dir / f"{length}m_consumption_ji2022_bvg.csv"
            for length in (7, 10, 12, 18)
        }
        default_vts = VehicleType.objects.filter(scenario=scenario)
        for length, path in consumption_paths.items():
            vts = default_vts.filter(length=length)
            dataframe = pd.read_csv(Path(path))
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
