import time
from copy import copy
from functools import partial
from pathlib import Path
import tempfile
from unittest.mock import MagicMock, patch
from datetime import datetime, timedelta
from typing import Iterable
import io
import zipfile

import pandas as pd
from django.conf import settings
from django.db.models import F
from django.http import HttpRequest
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

import django.apps
import core.deepcopy

# Create your tests here.
from django.utils.dateparse import parse_datetime
from django.utils.timezone import make_aware

import sqlalchemy
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool
from eflips.eval.output.prepare import power_and_occupancy

from ebustoolbox.schedule_readers import SimbaScheduleReader, EflipsIngestScheduleReaderDummy
from ebustoolbox.data import SqlAlchemyEngine, get_start_end_time
from core.models import Progress

from .import_export import visit_all_scenario_queries, ScenarioJSONImporterExporter
from . import tasks
from .forms import UploadFileForm
from .models import (
    BatteryType,
    ChargingPointType,
    DepotConfigurationWish,
    Notification,
    Route,
    Scenario,
    UploadedFile,
    VehicleType,
    Vehicle,
    Rotation,
    Station,
    Trip,
    Temperatures,
    Event,
    EventType,
    Consumption,
    VehicleClass,
    EnumVoltageLevel,
    EnumChargeType,
    EnumScenarioType,
)
from .tasks import run_simba_scenario
from .util import get_unique_task_id, validate_zip, ZipFileException

TMP_UPLOAD = settings.UPLOAD_PATH + "/temp"
TMP_STATICFILES_DIRS = settings.STATICFILES_DIRS + [settings.BASE_DIR / TMP_UPLOAD]


def castable_to_dict(objects: Iterable):
    if isinstance(next(iter(objects)), dict):
        return True
    try:
        [vars(o) for o in objects]
    except TypeError:
        return False
    return True


def cast_to_dict(objects: Iterable):
    if isinstance(next(iter(objects)), dict):
        return objects
    return [vars(obj) for obj in objects]


def objects_digger(objects, early_return=True, key_stack=None, instance_stack=None):
    """Digs through objects and yields key_stack and 'primitive' data suited for comparison

    The key_stack contains the keys of objects along the object path, e.g. an object
    containing an object foo, which contains an attribute bar which is a string "Baz" would yield
    [foo, bar] "baz"
    if multiple objects are passed all the values for foo.bar are yielded. Infinite recursion is
    handled through an instance stack which keeps track of instances which were searched already.
    each instance can only be searched once.
    """
    if key_stack is None:
        key_stack = []
    if instance_stack is None:
        instance_stack = set()

    new_objects = [o for o in objects]

    first_object = new_objects[0]
    comparable_types = (float, int, str, bool, type(None))

    if isinstance(first_object, comparable_types):
        yield key_stack, new_objects
        return

    if id(first_object) in instance_stack:
        return
    instance_stack.add(id(new_objects[0]))

    # new_objects are
    key_stack.append(None)

    dict_like = castable_to_dict(new_objects)
    if dict_like:
        dict_objects = cast_to_dict(new_objects)
        yield from dict_digger(early_return, instance_stack, key_stack, dict_objects)
        return

    list_like = isinstance(first_object, Iterable) and not dict_like
    if list_like:
        if early_return and isinstance(next(iter(first_object)), comparable_types):
            yield key_stack, new_objects
        else:
            yield from list_digger(early_return, instance_stack, key_stack, new_objects)
        return

    # if the new object is neither dict_like nor iterabl, it is some kind of leaf type, which was
    # not recognized as comparable_type. It is yielded here, and has to be handled.
    if not dict_like and not list_like:
        yield key_stack, new_objects


def list_digger(early_return, instance_stack, key_stack, new_objects):
    key_stack_copy = key_stack.copy()
    list_objects = []
    for obj in new_objects:
        list_objects.append(list(obj))
    for i, list_element in enumerate(list_objects[0]):
        try:
            key_stack_copy = [key for key in key_stack]
            key_stack_copy[-1] = i
            inner_objects = [o[i] for o in list_objects]
            for x in objects_digger(
                inner_objects,
                early_return=early_return,
                key_stack=key_stack_copy,
                instance_stack=instance_stack,
            ):
                yield x
        except IndexError:
            print("Early return due to lists of different length")
            print(key_stack_copy)
            yield key_stack_copy, new_objects
            break


def dict_digger(early_return, instance_stack, key_stack, new_objects):
    for key, value in new_objects[0].items():
        inner_objects = [o[key] for o in new_objects]
        key_stack_copy = [key for key in key_stack]
        key_stack_copy[-1] = key
        for x in objects_digger(
            inner_objects,
            early_return=early_return,
            key_stack=key_stack_copy,
            instance_stack=instance_stack,
        ):
            yield x


@override_settings(DEBUG=True)
def build_scenario():
    form = UploadFileForm()
    # Use all the initial and set values from the form as post data
    post_data = {
        f: form.fields[f].initial if form.fields[f].initial is not None else "" for f in form.fields
    }
    # create form with post data without extra files
    form = UploadFileForm(data=post_data, files=None)
    form.full_clean()

    # Empty request, since no files are used for this simulation.
    request = HttpRequest()

    django_scenario = tasks.input_files_to_database(form.cleaned_data, request)

    simba_schedule, args = tasks.get_schedule_from_db(django_scenario)
    for vt in VehicleType.objects.filter(scenario=django_scenario):
        # NOTE: Eflips needs masses for calculation
        vt.allowed_mass = 20_000
        vt.empty_mass = 10_000
        vt.width = 3
        vt.length = 12
        vt.height = 10
        query = Consumption.objects.filter(vehicle_class=VehicleClass.objects.get(vehicletype=vt))
        assert query.exists()
        vt.save()

    for station in Station.objects.filter(scenario=django_scenario):
        if station.amount_charging_places is None:
            station.amount_charging_places = 1
        if station.power_per_charger is None:
            station.power_per_charger = django_scenario.simba_options["cs_power_opps"]
        if station.power_total is None:
            station.power_total = django_scenario.simba_options["gc_power_opps"]
        station.save()
        if station.charge_type == EnumChargeType.DEPOT:
            DepotConfigurationWish.objects.create(
                scenario=django_scenario,
                station=station,
                auto_generate=True,
                default_power=150,
                standard_block_length=3,
            )
    django_scenario.task_id = get_unique_task_id()
    Temperatures.create_constant_temperatures(django_scenario, 20)

    return django_scenario, simba_schedule, args


class WriteReadScenarioToDatabase(TestCase):
    def testDatabaseEffects(self):
        """Test if a change in the database values results in changes in the schedule and scenario

        The database could contain data which has no effect on the simulation. To make sure the data
        is used in the simulation, the database is changed and the resulting schedule and scenario
        are compared to the original unchanged schedule and scenario. The test fails if the tested
        variations do not lead to differences. The differences are not checked for plausibility but
        only for their occurrence.
        """
        # create a scenario from the form
        django_scenario, simba_schedule, args = build_scenario()

        # get the schedule and args from the db
        simba_schedule_db, args_db = tasks.get_schedule_from_db(django_scenario)

        # get a vehicle_type which is "used"
        vehicle = Rotation.objects.filter(scenario=django_scenario).first().vehicle
        vehicle_type = vehicle.vehicle_type
        consumption_table = Consumption.objects.get(vehicle_class__vehicletype=vehicle_type)
        station = Station.objects.get(scenario=django_scenario, name="Station-0")

        vehicle_type.charging_curve[1][1] = vehicle_type.charging_curve[0][1] * 0.8
        vehicle_type.save()

        # mutate with instance, field name, value
        mutations = [
            (vehicle_type, "battery_capacity", 1),
            (vehicle_type, "charging_efficiency", 0.1),
            (
                vehicle_type,
                "minimum_charging_power",
                vehicle_type.charging_curve[0][1] * 0.99,
            ),
            (
                vehicle_type,
                "charging_curve",
                [[x[0], x[1] * 0.1] for x in vehicle_type.charging_curve],
            ),
            (station, "amount_charging_places", 1),
            (station, "power_per_charger", station.power_per_charger * 0.1),
            (station, "power_total", station.power_total * 0.1),
        ]
        if vehicle_type.consumption is not None:
            mutations.append((vehicle_type, "consumption", vehicle_type.consumption * 0.1))
        else:
            mutations.append(
                (
                    consumption_table,
                    "values",
                    [v * 0.1 for v in consumption_table.values],
                )
            )

        scen_db = simba_schedule_db.run(args_db)
        # running the schedule changes the schedule since it assigns vehicles. therefore load it
        # again to have a "vanilla" schedule
        original_database_schedule, original_db_args = tasks.get_schedule_from_db(django_scenario)

        # Now the database is mutated in various ways.
        # Each mutation must lead to a difference in the resulting schedule and scenario.
        # Both of these are checked against the original objects from above
        for mutation in mutations:
            instance = copy(mutation[0])
            vars(instance).update(dict(((mutation[1], mutation[2]),)))
            instance.save()
            mut_simba_schedule, args_db = tasks.get_schedule_from_db(django_scenario)
            # restore original value in case the instance changes
            instance = copy(mutation[0])
            instance.save()

            # Recursively search the schedule for primitive data which has to be not equal to the
            # database schedule in at least ONE case
            difference_found = False
            for key_stack, values in objects_digger(
                [original_database_schedule, mut_simba_schedule]
            ):
                try:
                    self.assertNotEqual(values[0], values[1], msg=key_stack)
                    difference_found = True
                    break
                except AssertionError:
                    # not every value has to differ
                    pass
            if not difference_found:
                raise AssertionError(
                    f"The Schedule read from the database does not diverge from the original one, "
                    f"although changes to the database were made. The mutation was: {mutation}"
                )
            mut_scen = mut_simba_schedule.run(args_db)
            # Recursively search the scenario for primitive data which has to be NOT equal to the
            # data created by the database schedule
            difference_found = False
            for key_stack, values in objects_digger([mut_scen, scen_db], early_return=False):
                ignore_key = False
                for key in ["electrified_stations", "vehicle_types"]:
                    if key in key_stack:
                        ignore_key = True
                if ignore_key:
                    continue
                try:
                    self.assertNotEqual(values[0], values[1], msg=key_stack)
                    difference_found = True
                    break
                except AssertionError:
                    # not every value has to differ
                    pass
            if not difference_found:
                raise AssertionError(
                    "The Schedule read from the database does not diverge from "
                    "the original one although changes to the database were made. "
                    f"The mutation was: {mutation}"
                )


class ModelTests(TestCase):
    def test_scenario_creation(self):
        scenario = Scenario.objects.create(name="Test Scenario", task_id=get_unique_task_id())
        self.assertEqual(str(scenario.name), "Test Scenario")

    def test_uploaded_file_creation(self):
        scenario = Scenario.objects.create(name="Test Scenario", task_id=get_unique_task_id())
        uploaded_file = UploadedFile.objects.create(scenario=scenario, file="test.txt")
        self.assertEqual(str(uploaded_file.file), "test.txt")

    def test_vehicle_type_creation(self):
        scenario = Scenario.objects.create(name="Test Scenario", task_id=get_unique_task_id())
        vehicle_type = VehicleType.objects.create(
            name="Test Type",
            scenario=scenario,
            width=2.5,
            length=12,
            height=3,
            charging_curve=[[0, 0], [1, 3]],
            opportunity_charging_capable=True,
            battery_capacity=100,
            charging_efficiency=0.95,
        )
        self.assertEqual(str(vehicle_type.name), "Test Type")

    def test_vehicle_creation(self):
        scenario = Scenario.objects.create(name="Test Scenario", task_id=get_unique_task_id())
        vehicle_type = VehicleType.objects.create(
            name="Test Type",
            scenario=scenario,
            width=2.5,
            length=12,
            height=3,
            charging_curve=[[0, 0], [1, 3]],
            opportunity_charging_capable=True,
            battery_capacity=100,
            charging_efficiency=0.95,
        )
        vehicle = Vehicle.objects.create(
            name="Test Vehicle", vehicle_type=vehicle_type, scenario=scenario
        )
        self.assertEqual(str(vehicle), "Test Vehicle")

    def test_rotation_creation(self):
        scenario = Scenario.objects.create(name="Test Scenario", task_id=get_unique_task_id())
        vehicle_type = VehicleType.objects.create(
            name="Test Type",
            scenario=scenario,
            width=2.5,
            length=12,
            height=3,
            charging_curve=[[0.0, 150], [1.0, 150]],
            opportunity_charging_capable=True,
            battery_capacity=100,
            charging_efficiency=0.95,
        )
        rotation = Rotation.objects.create(
            name="Test Rotation",
            scenario=scenario,
            allow_opportunity_charging=True,
            vehicle_type=vehicle_type,
        )
        self.assertEqual(str(rotation.name), "Test Rotation")

    def test_station_creation(self):
        scenario = Scenario.objects.create(name="Test Scenario", task_id=get_unique_task_id())
        station = Station.objects.create(
            geom="POINT(0 0 0)", name="Test Station", scenario=scenario
        )
        self.assertEqual(str(station.name), "Test Station")

    def test_trip_creation(self):
        scenario = Scenario.objects.create(name="Test Scenario", task_id=get_unique_task_id())
        vehicle_type = VehicleType.objects.create(
            name="Test Type",
            scenario=scenario,
            width=2.5,
            length=12,
            height=3,
            charging_curve=[[0.0, 150], [1.0, 150]],
            opportunity_charging_capable=True,
            battery_capacity=100,
            charging_efficiency=0.95,
        )
        rotation = Rotation.objects.create(
            name="Test Rotation",
            scenario=scenario,
            allow_opportunity_charging=True,
            vehicle_type=vehicle_type,
        )
        departure_station = Station.objects.create(
            geom="POINT(0 0 0)", name="Departure Station", scenario=scenario
        )
        arrival_station = Station.objects.create(
            geom="POINT(1 1 1)", name="Arrival Station", scenario=scenario
        )
        route = Route(
            name="Test Route",
            scenario=scenario,
            departure_station=departure_station,
            arrival_station=arrival_station,
            distance=100,
        )
        route.save()
        trip = Trip.objects.create(
            scenario=scenario,
            rotation=rotation,
            route=route,
            departure_time=parse_datetime("2023-08-14 10:00:00"),
            arrival_time=parse_datetime("2023-08-14 11:00:00"),
        )
        self.assertEqual(trip.duration_in_seconds, 3600)
        self.assertEqual(trip.incline, 0.01)
        self.assertEqual(trip.speed, 100 / 3600)


class ScenarioTestCase(TestCase):
    def setUp(self):
        # Create test instances of your model
        Scenario.objects.create(name="Instance 1", task_id=get_unique_task_id())
        time.sleep(0.01)
        Scenario.objects.create(name="Instance 2", task_id=get_unique_task_id())

    def test_model_creation(self):
        instance_1 = Scenario.objects.get(name="Instance 1")
        instance_2 = Scenario.objects.get(name="Instance 2")
        self.assertGreater(instance_2.created, instance_1.created)
        self.assertIsNone(instance_1.finished)
        self.assertIsInstance(instance_1.simba_options, dict)


@override_settings(SECURE_SSL_REDIRECT=False)
class DeleteScenarioTestCase(TestCase):
    def setUp(self):
        user_model = django.apps.apps.get_model("auth", "User")
        self.manager = user_model.objects.create_user("manager", password="pw")
        self.other = user_model.objects.create_user("other", password="pw")
        self.staff = user_model.objects.create_user("staff", password="pw", is_staff=True)

    def create_scenario(self, manager=None):
        return Scenario.objects.create(
            name="Delete me", task_id=get_unique_task_id(), manager=manager
        )

    def delete(self, scenario, user=None, method="post"):
        if user is not None:
            self.client.force_login(user)
        url = reverse("simba:delete", kwargs={"task_id": scenario.task_id})
        return getattr(self.client, method)(url)

    def test_manager_can_delete(self):
        scenario = self.create_scenario(self.manager)
        response = self.delete(scenario, self.manager)
        self.assertRedirects(response, reverse("simba:dashboard"), fetch_redirect_response=False)
        self.assertFalse(Scenario.objects.filter(id=scenario.id).exists())

    def test_other_user_cannot_delete(self):
        scenario = self.create_scenario(self.manager)
        self.assertEqual(self.delete(scenario, self.other).status_code, 403)
        self.assertTrue(Scenario.objects.filter(id=scenario.id).exists())

    def test_get_not_allowed(self):
        scenario = self.create_scenario(self.manager)
        self.assertEqual(self.delete(scenario, self.manager, method="get").status_code, 405)
        self.assertTrue(Scenario.objects.filter(id=scenario.id).exists())

    def test_anonymous_redirected_to_login(self):
        scenario = self.create_scenario(self.manager)
        response = self.delete(scenario)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/login/"))
        self.assertTrue(Scenario.objects.filter(id=scenario.id).exists())

    def test_unmanaged_scenario_only_staff(self):
        scenario = self.create_scenario()
        self.assertEqual(self.delete(scenario, self.other).status_code, 403)
        self.assertTrue(Scenario.objects.filter(id=scenario.id).exists())
        response = self.delete(scenario, self.staff)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Scenario.objects.filter(id=scenario.id).exists())


class EflipsIngestTestCase(TransactionTestCase):
    def test_not_electrified_stations_are_not_electrifiable(self):
        scenario = Scenario.objects.create(name="Ingest", task_id=get_unique_task_id())
        progress = Progress.objects.create(task_id=get_unique_task_id(), scenario=scenario)
        with tempfile.TemporaryDirectory() as tmp_dir:
            random_text_file = Path(tmp_dir, "random.txt")
            random_text_file.write_text("random text")
            reader = EflipsIngestScheduleReaderDummy(
                random_text_file=str(random_text_file),
                name="Dummy",
                depot_count=1,
                line_count=2,
                rotation_per_line=1,
                opportunity_charging=True,
                bus_type="SINGLE_DECKER",
            )
            reader.set_observer(progress)
            # don't pool connections, so the test database can be dropped afterwards
            no_pool_engine = partial(sqlalchemy.create_engine, poolclass=NullPool)
            with (
                patch("ebustoolbox.schedule_readers.create_engine", no_pool_engine),
                patch("eflips.ingest.dummy.create_engine", no_pool_engine),
            ):
                assert reader.write_to_db(scenario.id), reader.get_errors()

        stations = Station.objects.filter(scenario=scenario)
        assert stations.filter(is_electrified=False).exists()
        assert not stations.filter(is_electrified=False, is_electrifiable=True).exists()
        # electrified stations keep is_electrifiable=True
        assert stations.filter(is_electrified=True, is_electrifiable=True).exists()


class SimulationTestCase(TransactionTestCase):
    def test_flex_band_off(self):
        django_scenario, simba_schedule, args = build_scenario()
        args.skip_flex_report = False
        django_scenario.options = vars(args)
        django_scenario.save()
        django_scenario.refresh_from_db()
        # switching the flex_report_on does not work
        assert django_scenario.options["skip_flex_report"] is False
        # Even though the flag is set in the database, simba will ignore it
        simba_schedule, simba_scenario = run_simba_scenario(django_scenario)
        # no flex_band calculations are found
        assert simba_scenario.flex_bands is None, "Flex bands should be turned off"

    def create_depot_simulation(self):
        # PROBLEM: test scenario has no CHARGING_DEPOT events, just DRIVING and STANDBY_DEPARTURE
        # => can't test depot charging with this
        # HACK: change long STANDBY_DEPARTURE to CHARGING_DEPOT events and all stations to depots
        django_scenario, simba_schedule, args = build_scenario()
        django_scenario.simba_options = {"HORIZON": 1, "perfect_foresight": False}
        django_scenario.save(update_fields=["simba_options"])
        # run scenario, create events
        run_simba_scenario(django_scenario=django_scenario)
        django_scenario.event_set.filter(
            event_type=EventType.STANDBY_DEPARTURE,
            # only events long enough for charging
            time_start__lte=F("time_end") - timedelta(minutes=30),
        ).update(
            event_type=EventType.CHARGING_DEPOT,
            soc_end=1.0,
        )
        django_scenario.station_set.update(
            is_electrified=True, charge_type=EnumChargeType.DEPOT, voltage_level="MV"
        )
        return django_scenario

    def test_simulate_depot_strategy(self):
        django_scenario = self.create_depot_simulation()
        spiceev_scenario_dict = tasks.create_spiceev_scenario_dict(django_scenario)
        # unknown strategy
        with self.assertRaises(NotImplementedError):
            tasks.simulate_depot_strategy(spiceev_scenario_dict, "error")

        # simulate with SpiceEV strategies
        for strategy in ("greedy", "balanced", "peak_shaving"):
            spiceev_scenario = tasks.simulate_depot_strategy(spiceev_scenario_dict, strategy)
            self.assertEqual(spiceev_scenario.step_i, spiceev_scenario.n_intervals)

    def test_replace_event_timeseries(self):
        django_scenario = self.create_depot_simulation()
        event = (
            django_scenario.event_set.filter(event_type=EventType.CHARGING_DEPOT)
            .order_by("id")
            .last()
        )
        num_ts = len(event.timeseries["time"])
        # check start/end soc
        assert event.soc_start != event.soc_end
        soc_end = event.soc_end
        with self.assertLogs(logger="custom") as cm:
            tasks.replace_event_timeseries(event, [event.soc_start] * num_ts)
            # Check if any log entry contains the substring
            self.assertTrue(
                any("Depot Charging Simulation diverged" in message for message in cm.output),
                "Error log not found",
            )
        event.soc_end = soc_end
        with self.assertLogs(logger="custom") as cm:
            tasks.replace_event_timeseries(event, [event.soc_end] * num_ts)
            self.assertTrue(
                any("Depot Charging Simulation diverged" in message for message in cm.output),
                "Error log not found",
            )

        # check None values
        with self.assertRaises(AssertionError):
            tasks.replace_event_timeseries(
                event, [event.soc_start, None] + [event.soc_end] * (num_ts - 2)
            )

        # success
        tasks.replace_event_timeseries(
            event, [event.soc_start] + [0] * (num_ts - 2) + [event.soc_end]
        )
        assert event.timeseries["soc"][1] == 0

    def test_apply_depot_stratgy_second_timesteps(self):
        # basic test
        django_scenario = self.create_depot_simulation()
        charge_evts = django_scenario.event_set.filter(
            event_type=EventType.CHARGING_DEPOT
        ).order_by("time_start")
        first_evt = charge_evts.first()
        first_evt.time_start = first_evt.time_start.replace(second=1)
        first_evt.time_end = first_evt.time_end.replace(second=59)
        first_evt.save()

        tasks.apply_depot_strategy(django_scenario, "greedy")
        # only one charging event per vehicle, so split_vehicles does not do much
        tasks.apply_depot_strategy(django_scenario, "balanced", split_vehicles=True)

    def test_apply_depot_strategy_basic(self):
        # basic test
        django_scenario = self.create_depot_simulation()
        tasks.apply_depot_strategy(django_scenario, "greedy")
        # only one charging event per vehicle, so split_vehicles does not do much
        tasks.apply_depot_strategy(django_scenario, "balanced", split_vehicles=True)

    def test_apply_depot_strategy_standby_departure(self):
        # is standby departure used for charging as well?
        django_scenario = self.create_depot_simulation()
        # find first depot charging
        charge_evt = (
            django_scenario.event_set.filter(event_type=EventType.CHARGING_DEPOT)
            .order_by("time_start")
            .first()
        )
        # find next event
        next_evt = django_scenario.event_set.get(
            vehicle=charge_evt.vehicle, time_start=charge_evt.time_end
        )
        # adjust next event, so a standby departure event fits
        adjusted_start_time = next_evt.time_start.replace(
            hour=next_evt.time_start.hour + 1, minute=0
        )
        assert adjusted_start_time < next_evt.time_end
        next_evt.time_start = adjusted_start_time
        next_evt.soc_start = charge_evt.soc_end
        next_evt.save(update_fields=["time_start", "soc_start"])
        # insert standby departure event
        standby_evt = Event.objects.create(
            scenario=django_scenario,
            vehicle_type=charge_evt.vehicle_type,
            vehicle=charge_evt.vehicle,
            station=charge_evt.station,
            trip=charge_evt.trip,
            area=charge_evt.area,
            subloc_no=charge_evt.subloc_no,
            time_start=charge_evt.time_end,
            time_end=adjusted_start_time,
            soc_start=charge_evt.soc_end,
            soc_end=charge_evt.soc_end,
            event_type=EventType.STANDBY_DEPARTURE,
            description="dummy standby departure",
            timeseries={"time": list(), "soc": list()},
        )
        original_standby_duration = standby_evt.get_duration()
        # run simulation
        tasks.apply_depot_strategy(django_scenario, "balanced")
        # simulation should stretch charging into standby departure, adjusting times
        charge_evt.refresh_from_db()
        standby_evt.refresh_from_db()
        next_evt.refresh_from_db()
        # basic sanity checks
        self.assertEqual(charge_evt.time_end, standby_evt.time_start)
        self.assertEqual(standby_evt.time_end, next_evt.time_start)
        self.assertEqual(charge_evt.soc_end, standby_evt.soc_start)
        self.assertEqual(standby_evt.soc_end, next_evt.soc_start)
        self.assertEqual(standby_evt.soc_start, standby_evt.soc_end)
        # standby duration should be shorter
        adjusted_standby_duration = standby_evt.get_duration()
        assert adjusted_standby_duration < original_standby_duration


class ConsumptionTestCase(TransactionTestCase):
    def test_missing_temperature(self):
        django_scenario, simba_schedule, args = build_scenario()
        Temperatures.objects.filter(scenario=django_scenario).delete()
        missing_temp_text = (
            "uses a consumption LUT for consumption calculation but the scenario "
            "has no Temperature object for temperature lookup. Default value for "
            "temperature of 20 °C is used."
        )
        with self.assertLogs(logger="custom") as cm:
            schedule, args = tasks.get_schedule_from_db(django_scenario)
            # Check if any log entry contains the substring
            self.assertTrue(
                any(missing_temp_text in message for message in cm.output),
                "Expected log message not found in output",
            )
        # Add a temperature object
        temp = create_temperatures(django_scenario)
        # capture debug logs, since no warning is expected here
        with self.assertLogs(logger="custom", level="DEBUG") as cm:
            schedule, args = tasks.get_schedule_from_db(django_scenario)
            # Check if any log entry contains the substring
            self.assertFalse(
                any(missing_temp_text in message for message in cm.output),
                "Expected log message not found in output",
            )
        temp.id = None
        temp.save()
        assert Temperatures.objects.filter(scenario=django_scenario).count() == 2
        # Two temperatures for the same scenario should raise an exception
        self.assertRaises(Exception, tasks.get_schedule_from_db, django_scenario=django_scenario)

    def test_sim_with_consumption(self):
        django_scenario, simba_schedule, args = build_scenario()
        vehicle_types = VehicleType.objects.filter(scenario=django_scenario)
        cons = Consumption.objects.filter(scenario=django_scenario)

        # consumption.scenario and vehicle_classes are not nullable
        def check_nullable_scenario(consumption):
            consumption.scenario = None
            consumption.save()

        def check_nullable_vehicle_class(consumption):
            consumption.vehicle_class = None
            consumption.save()

        with self.assertRaises(Exception):
            check_nullable_scenario(cons.first())

        with self.assertRaises(Exception):
            check_nullable_vehicle_class(cons.first())

        for vt in vehicle_types:
            vt.consumption = None
            vt.vehicle_classes.set([])
            vt.save()

        # Should fail because neither vehicle_type has consumption nor a consumption points towards
        # the vehicle via vehicle_class
        self.assertRaises(Exception, run_simba_scenario, django_scenario=django_scenario)

        for vt in vehicle_types:
            vt.consumption = 1
            vt.save()

        # Does not fail with consumption
        run_simba_scenario(django_scenario=django_scenario)
        sum_consumption = 0
        for event in Event.objects.filter(scenario=django_scenario, event_type=EventType.DRIVING):
            sum_consumption += event.soc_end - event.soc_start

        for vt in vehicle_types:
            vt.consumption *= 2
            vt.save()

        # Does not fail with consumption
        run_simba_scenario(django_scenario=django_scenario)
        sum_consumption_double = 0
        for event in Event.objects.filter(scenario=django_scenario, event_type=EventType.DRIVING):
            sum_consumption_double += event.soc_end - event.soc_start

        self.assertAlmostEqual(sum_consumption * 2, sum_consumption_double)

        for vt in vehicle_types:
            vt.vehicle_classes.add(VehicleClass.objects.first())

        # Should fail because vehicle_type has consumption but also consumption objects point
        # towards the same vehicle type
        self.assertRaises(Exception, run_simba_scenario, django_scenario=django_scenario)

        for vt in vehicle_types:
            vt.consumption = None
            vt.save()

        # Does not fail with consumption table
        run_simba_scenario(django_scenario=django_scenario)
        sum_consumption = 0
        for event in Event.objects.filter(scenario=django_scenario, event_type=EventType.DRIVING):
            sum_consumption += event.soc_end - event.soc_start

        assert Consumption.objects.all().count() == 1
        consumption = Consumption.objects.first()
        consumption.values = [v * 2 for v in consumption.values]
        consumption.save()

        run_simba_scenario(django_scenario=django_scenario)
        sum_consumption_double = 0
        for event in Event.objects.filter(scenario=django_scenario, event_type=EventType.DRIVING):
            sum_consumption_double += event.soc_end - event.soc_start

    def test_consumption_from_df(self):
        django_scenario, simba_schedule, args = build_scenario()
        # incline = HeightDifference/Distance
        # level_of_loading = Load/MaxLoad of the VehicleType
        # Speed in km/h
        # t_amb ambient temperature in °C
        # consumption in kWh/km
        # eg combinations of no incline, incline, empty bus, full bus, slow bus and fast bus,
        # low temp and high temp
        data_points = [
            [0, 0, 5, -6, 10],
            [0.1, 0, 5, -6, 20],
            [0, 1, 5, -6, 15],
            [0.1, 1, 5, -6, 30],
            [0, 0, 50, -6, 1],
            [0.1, 0, 50, -6, 2],
            [0, 1, 50, -6, 1.5],
            [0.1, 1, 50, -6, 3],
            [0, 0, 5, 28, 5],
            [0.1, 0, 5, 28, 10],
            [0, 1, 5, 28, 7.5],
            [0.1, 1, 5, 28, 15],
            [0, 0, 50, 28, 0.5],
            [0.1, 0, 50, 28, 1],
            [0, 1, 50, 28, 0.75],
            [0.1, 1, 50, 28, 1.5],
            # eg 10% incline, 100% full bus, 50 km/h, +28°C leads to consumption of 1.5 kWh/km
        ]
        df = pd.DataFrame(
            columns=[
                "incline",
                "level_of_loading",
                "mean_speed_kmh",
                "t_amb",
                "consumption_kwh_per_km",
            ],
            data=data_points,
        )
        run_simba_scenario(django_scenario=django_scenario)
        sum_consumption = 0
        for event in Event.objects.filter(scenario=django_scenario, event_type=EventType.DRIVING):
            sum_consumption += event.soc_end - event.soc_start

        consumption = Consumption.from_df(df)
        vc = VehicleClass.objects.first()
        Consumption.objects.filter(vehicle_class=vc).delete()
        consumption.vehicle_class = vc

        consumption.scenario = django_scenario
        consumption.save()
        run_simba_scenario(django_scenario=django_scenario)
        sum_consumption_new = 0
        for event in Event.objects.filter(scenario=django_scenario, event_type=EventType.DRIVING):
            sum_consumption_new += event.soc_end - event.soc_start
        assert sum_consumption_new != sum_consumption

    def test_get_consumption(self):
        scenario = Scenario.objects.create(name="my scenario", task_id=get_unique_task_id())
        vehicle_class = VehicleClass.objects.create(name="my vehicle class", scenario=scenario)
        consumption_instance = Consumption.objects.create(
            name="My Consumption",
            columns=["speed", "other"],
            data_points=[[10, 1], [100, 3]],
            values=[1, 2],
            vehicle_class=vehicle_class,
            scenario=scenario,
        )

        assert consumption_instance.get_consumption({"speed": 10, "other": 1}) == 1
        assert consumption_instance.get_consumption((10, 1)) == 1
        assert consumption_instance.get_consumption({"speed": 100, "other": 3}) == 2
        assert consumption_instance.get_consumption((100, 3)) == 2
        assert consumption_instance.get_consumption((999, 3)) == 2

        c1 = Consumption.objects.create(
            name="My Other Consumption",
            columns=[
                "speed",
            ],
            data_points=[1, 10, 50, 100],
            values=[1, 2, 3, 50],
            vehicle_class=vehicle_class,
            scenario=scenario,
        )
        c2 = Consumption.objects.create(
            name="My Other Consumption 2",
            columns=[
                "speed",
            ],
            data_points=[[1], [10], [50], [100]],
            values=[1, 2, 3, 50],
            vehicle_class=vehicle_class,
            scenario=scenario,
        )
        assert c1.get_consumption((1)) == 1 == c2.get_consumption((1))
        assert c1.get_consumption((5.5)) == 1.5 == c2.get_consumption((5.5))
        assert c1.get_consumption((30)) == 2.5 == c2.get_consumption((30))
        assert c1.get_consumption((100)) == 50 == c2.get_consumption((100))
        assert c1.get_consumption((300)) == 50 == c2.get_consumption((300))
        assert c2.nearest_interpolator(99) == 50

        # multidim with more values so linear nd interpol works
        c = Consumption.objects.create(
            name="My Consumption with multidim",
            columns=["speed", "other", "other2"],
            data_points=[
                [10, 20, 1],
                [10, 20, 3],
                [10, 30, 1],
                [10, 30, 3],
                [0, 20, 1],
                [0, 20, 3],
                [0, 30, 1],
                [0, 30, 3],
            ],
            values=[1, 2, 3, 4, 5, 6, 7, 8],
            vehicle_class=vehicle_class,
            scenario=scenario,
        )
        self.assertAlmostEqual(c.get_consumption((10, 20, 1)), 1)
        self.assertAlmostEqual(c.get_consumption((5, 20, 1)), 3)
        self.assertAlmostEqual(c.get_consumption((10, 20, 2)), 1.5)
        self.assertAlmostEqual(c.get_consumption((10, 25, 3)), 3)
        delta = 1e-9
        self.assertAlmostEqual(c.get_consumption((0 + delta, 30 - delta, 3 - delta)), 8)
        self.assertNotEqual(c.get_consumption((0 + delta, 30 - delta, 3 - delta)), 8)


class TripTestCase(TestCase):
    def test_level_of_loading(self):
        django_scenario, simba_schedule, args = build_scenario()
        def_allowed_mass = 200
        def_empty_mass = 100
        for vt in VehicleType.objects.filter(scenario=django_scenario):
            vt.allowed_mass = 200
            vt.empty_mass = 100
            vt.save()

        rotation = Rotation.objects.filter(scenario=django_scenario).first()
        trip = Trip.objects.filter(rotation=rotation).order_by("arrival_time").first()
        trip.loaded_mass = 0
        trip.save()
        schedule, args = tasks.get_schedule_from_db(django_scenario)
        schedule_trip = schedule.rotations[rotation.id].trips[0]

        # make sure the right trip is identified
        assert schedule_trip.arrival_time == trip.arrival_time
        assert schedule_trip.departure_time == trip.departure_time

        assert schedule_trip.level_of_loading == 0

        trip.loaded_mass = 50
        trip.save()
        schedule, args = tasks.get_schedule_from_db(django_scenario)
        schedule_trip = schedule.rotations[rotation.id].trips[0]
        assert schedule_trip.level_of_loading == trip.loaded_mass / (
            def_allowed_mass - def_empty_mass
        )

        trip.loaded_mass = 200
        trip.save()
        # make sure warning is given when overloading
        with self.assertLogs(logger="custom") as cm:
            schedule, args = tasks.get_schedule_from_db(django_scenario)
            # Check if any log entry contains the substring
            self.assertTrue(
                any("Level of loading is out of [0,1] range" in message for message in cm.output),
                "Expected log message not found in output",
            )

        # make sure warning is given when underloading
        trip.loaded_mass = -1
        trip.save()
        with self.assertLogs(logger="custom") as cm:
            schedule, args = tasks.get_schedule_from_db(django_scenario)
            # Check if any log entry contains the substring
            self.assertTrue(
                any("Level of loading is out of [0,1] range" in message for message in cm.output),
                "Expected log message not found in output",
            )

        trip.loaded_mass = None
        trip.save()
        with self.assertLogs(logger="custom") as cm:
            schedule, args = tasks.get_schedule_from_db(django_scenario)
            # Check if any log entry contains the substring
            self.assertTrue(
                any(
                    "has no loaded mass but the vehicle_type which services this" in message
                    for message in cm.output
                ),
                "Expected log message not found in output",
            )

        for allowed_mass, empty_mass in [[None, None], [None, 100], [100, None]]:
            for vt in VehicleType.objects.filter(scenario=django_scenario):
                vt.allowed_mass = allowed_mass
                vt.empty_mass = empty_mass
                vt.save()
            with self.assertLogs(logger="custom") as cm:
                schedule, args = tasks.get_schedule_from_db(django_scenario)
                # Check if any log entry contains the substring
                self.assertTrue(
                    any(
                        "is serviced by a vehicle_type with a consumption lut. "
                        "The vehicle_type does not contain the allowed and empty mass." in message
                        for message in cm.output
                    ),
                    "Expected log message not found in output",
                )


class AllowOppChargingTestCase(TestCase):
    def test_allow_opp_charging(self):
        django_scenario, simba_schedule, args = build_scenario()
        for station in Station.objects.filter(scenario=django_scenario):
            if station.charge_type == EnumChargeType.DEPOT:
                continue
            station.is_electrified = True
            station.total_power = 10_000
            station.power_per_charger = 500
            station.charge_type = EnumChargeType.OPPORTUNITY
            station.voltage_level = EnumVoltageLevel.VOLTAGE_HV
            station.save()

        for rot in Rotation.objects.filter(scenario=django_scenario):
            rot.allow_opportunity_charging = False
            rot.save()

        for vt in VehicleType.objects.filter(scenario=django_scenario):
            vt.opportunity_charging_capable = True
            vt.save()

        assert tasks.is_consistent(django_scenario)
        sched, scen = run_simba_scenario(django_scenario)
        assert (
            Event.objects.filter(
                scenario=django_scenario, event_type=EventType.CHARGING_OPPORTUNITY
            ).count()
            == 0
        )

        for vt in VehicleType.objects.filter(scenario=django_scenario):
            vt.opportunity_charging_capable = False
            vt.save()

        run_simba_scenario(django_scenario)
        assert (
            Event.objects.filter(
                scenario=django_scenario, event_type=EventType.CHARGING_OPPORTUNITY
            ).count()
            == 0
        )

        for rot in Rotation.objects.filter(scenario=django_scenario):
            rot.allow_opportunity_charging = True
            rot.save()

        run_simba_scenario(django_scenario)

        assert (
            Event.objects.filter(
                scenario=django_scenario, event_type=EventType.CHARGING_OPPORTUNITY
            ).count()
            == 0
        )

        # Create case with both vehicle type being capable of opp charging and rotation allowing
        # opp charging. This should create charging opportunity events
        for vt in VehicleType.objects.filter(scenario=django_scenario):
            vt.opportunity_charging_capable = True
            vt.save()

        run_simba_scenario(django_scenario)
        assert (
            Event.objects.filter(
                scenario=django_scenario, event_type=EventType.CHARGING_OPPORTUNITY
            ).count()
            > 0
        )


class OpportunityChargingTimeseriesTestCase(TransactionTestCase):
    """The SoC timeseries SimBA writes has to lie inside the event it belongs to.

    `eflips.eval.output.prepare.power_and_occupancy()` requires it, and asserts bare when it does
    not hold, so this runs the smallest terminus-charging simulation the fixtures allow and then
    asks eflips-eval for that station.

    TransactionTestCase rather than TestCase: power_and_occupancy reads through its own SQLAlchemy
    connection, which cannot see rows still sitting in an uncommitted test transaction.
    """

    def setUp(self):
        super().setUp()
        # SqlAlchemyEngine is a process-wide singleton over a QueuePool, so closing the Session
        # only returns its connection to the pool -- the backend session stays attached to the
        # test database and Django's DROP DATABASE at the end of the run fails with ObjectInUse.
        # Registered as a cleanup rather than in tearDown so a failing assertion still releases it.
        self.addCleanup(SqlAlchemyEngine.dispose)

    def build_opportunity_charging_scenario(self):
        """Simulate the test schedule with terminus charging switched on.

        SimBA anchors its simulation step grid at `get_departure_of_first_trip() - signal_time_dif`
        with signal_time_dif in whole minutes. The grid step is defined by the simulation interval
        which defaults to 1 minute. Schedules with different second values for arrival/departure from
        the first departure, do not align with the grid.

        For depots this problem was fixed inside the toolchain, by replacing the timeseries after
        the depot strategy was applied. A simple fix was used forcing the first and last value to
        the bounds of the event (e.time_start, e.time_end), which are unaffected by interval calculations.

        When simba is run on its own, or when analyzing opportunity stations, a misalignment could
        still happen. By reusing the above implementation on each event at event creation,
        no misalignment should exist.
        """
        django_scenario, unused_schedule, unused_args = build_scenario()

        first_trip = (
            Trip.objects.filter(scenario=django_scenario).order_by("departure_time").first()
        )
        first_trip.departure_time -= timedelta(seconds=45)
        first_trip.save(update_fields=["departure_time"])

        for station in Station.objects.filter(scenario=django_scenario):
            if station.charge_type == EnumChargeType.DEPOT:
                continue
            station.is_electrified = True
            station.charge_type = EnumChargeType.OPPORTUNITY
            station.voltage_level = EnumVoltageLevel.VOLTAGE_HV
            station.power_per_charger = 500
            station.total_power = 10_000
            station.save()

        Rotation.objects.filter(scenario=django_scenario).update(allow_opportunity_charging=True)
        VehicleType.objects.filter(scenario=django_scenario).update(
            opportunity_charging_capable=True
        )

        run_simba_scenario(django_scenario)
        return django_scenario

    def test_charging_timeseries_stays_inside_its_event(self):
        django_scenario = self.build_opportunity_charging_scenario()

        events = list(
            Event.objects.filter(
                scenario=django_scenario, event_type=EventType.CHARGING_OPPORTUNITY
            ).exclude(timeseries=None)
        )
        self.assertGreater(len(events), 0, "the fixture produced no opportunity charging events")

        for event in events:
            times = [parse_datetime(t) for t in event.timeseries["time"]]
            self.assertGreaterEqual(
                times[0],
                event.time_start,
                f"event {event.id} starts sampling {times[0] - event.time_start} before it begins",
            )
            self.assertLessEqual(
                times[-1],
                event.time_end,
                f"event {event.id} keeps sampling {times[-1] - event.time_end} past its end",
            )

    def test_eflips_eval_accepts_a_terminus_station(self):
        django_scenario = self.build_opportunity_charging_scenario()

        station = (
            Station.objects.filter(
                scenario=django_scenario,
                charge_type=EnumChargeType.OPPORTUNITY,
                event__event_type=EventType.CHARGING_OPPORTUNITY,
            )
            .distinct()
            .first()
        )
        self.assertIsNotNone(station, "no terminus station saw a charging event")

        sim_start, sim_end = get_start_end_time(django_scenario)
        # Raises AssertionError inside power_and_occupancy if any sample sits outside its event
        with Session(SqlAlchemyEngine.get_engine()) as session:
            frame = power_and_occupancy(
                [],
                session,
                temporal_resolution=60,
                station_id=station.id,
                sim_start_time=sim_start,
                sim_end_time=sim_end,
            )

        self.assertFalse(frame.empty, "eflips-eval returned no rows for a station that charged")
        self.assertGreater(frame["power"].max(), 0, "eflips-eval reported no power at the station")


def create_temperatures(scenario):
    date1 = make_aware(datetime(year=2024, month=1, day=1))
    dt = timedelta(hours=5)
    date2 = date1 + dt
    date3 = date1 - timedelta(days=5)
    temp1 = 25
    temp2 = 0
    temp3 = 100
    t_instance = Temperatures(
        scenario=scenario,
        name="First Temperatures",
        use_only_time=False,
        datetimes=[date1, date2, date3],
        data=[temp1, temp2, temp3],
    )
    t_instance.save()
    return t_instance


class TemperaturesTestCase(TestCase):
    def test_model_creation(self):
        date1 = make_aware(datetime(year=2024, month=1, day=1))
        dt = timedelta(hours=5)
        date2 = date1 + dt
        date3 = date1 - timedelta(days=5)
        temp1 = 25
        temp2 = 0
        temp3 = 100
        t_instance = Temperatures(
            scenario=Scenario.objects.create(name="Scenario", task_id=get_unique_task_id()),
            name="First Temperatures",
            use_only_time=False,
            datetimes=[date1, date2, date3],
            data=[temp1, temp2, temp3],
        )
        t_instance.save()
        pk = t_instance.pk

        # look up of temperatures using the look up functions
        assert t_instance.get_interpolated_temperature(date1) == temp1
        assert t_instance.get_closest_temperature(date1) == temp1
        assert t_instance.get_interpolated_temperature(date2) == temp2
        assert t_instance.get_closest_temperature(date2) == temp2
        assert t_instance.get_interpolated_temperature(date3) == temp3
        assert t_instance.get_closest_temperature(date3) == temp3
        assert t_instance.get_interpolated_temperature(date1 + dt / 2) == (temp1 + temp2) / 2

        assert t_instance.get_closest_temperature(date1 + dt / 2.01) == temp1
        assert t_instance.get_closest_temperature(date1 + dt / 1.99) == temp2

        # Use only time works if only datetimes from a single date are passed
        t_instance = Temperatures(
            scenario=Scenario.objects.get(pk=Scenario.get_default_pk()),
            name="Second Temperatures",
            use_only_time=True,
            datetimes=[date1, date2],
            data=[temp1, temp2],
        )
        t_instance.save()
        assert t_instance.get_interpolated_temperature(date1) == temp1
        assert t_instance.get_interpolated_temperature(date1 + timedelta(days=1)) == temp1
        assert t_instance.get_interpolated_temperature(date1 + timedelta(days=1) + dt) == temp2

        assert t_instance.get_closest_temperature(date1) == temp1
        assert t_instance.get_closest_temperature(date1 + timedelta(days=1)) == temp1
        assert t_instance.get_closest_temperature(date1 + timedelta(days=1) + dt) == temp2

        # Previous dates get the last possible value
        assert t_instance.get_interpolated_temperature(date3) == temp1

        # new temperature instance will use its own function
        t = Temperatures.objects.get(pk=pk)
        assert t.get_interpolated_temperature(date3) == temp3

        t_instance = Temperatures(
            scenario=Scenario.objects.get(pk=Scenario.get_default_pk()),
            name="Max. Temperatures Berlin",
            use_only_time=True,
            datetimes=[date1, date2, date3],
            data=[temp1, temp2, temp3],
        )
        # Different dates raise an attribute error
        self.assertRaises(AttributeError, t_instance.save)


class ZeroDurationTripTest(TestCase):
    def test_merging_stations(self):
        """Insert some zero duration trips and zero distance trips and check they are merged"""
        django_scenario, simba_schedule, args = build_scenario()
        rotations = list(Rotation.objects.filter(scenario=django_scenario))

        # Mutate some trips so they have intermediate stops in depots
        rotation = rotations[1]
        trips = list(
            Trip.objects.filter(rotation=rotation)
            .order_by("arrival_time")
            .select_related("route", "route__arrival_station", "route__departure_station")
        )
        assert (
            len(trips) > 4
        ), "The test needs a rotation with at least 3 trips, to properly test handling of intermediate depots stops"
        trips[1].arrival_time = trips[1].departure_time
        print(trips[1].route.arrival_station)
        print(trips[1].route.departure_station)
        trips[1].save()
        trips[2].route.distance = 0
        trips[2].route.save()
        print(trips[2].route.arrival_station)
        print(trips[2].route.departure_station)

        # Split the rotations of the source but also notify the child
        # for testing passing the same scenario works
        assert Notification.objects.filter(scenario=django_scenario).count() == 0
        tasks.ScheduleStationMerger.transform_zero_duration_trips(django_scenario)
        cleaned_trips = list(Trip.objects.filter(rotation=rotation).order_by("arrival_time"))
        cleaned_ids = [t.id for t in cleaned_trips]
        assert trips[1].id not in cleaned_ids
        assert trips[2].id not in cleaned_ids
        assert trips[3].id in cleaned_ids
        assert trips[0].id in cleaned_ids

        cleaned_stations_ids = Station.objects.filter(scenario=django_scenario).values_list(
            "id", flat=True
        )
        # Check that old stations dont exist anymore
        assert trips[1].route.arrival_station.id not in cleaned_stations_ids
        assert trips[1].route.departure_station.id not in cleaned_stations_ids
        assert trips[2].route.arrival_station.id not in cleaned_stations_ids
        assert trips[3].route.departure_station.id not in cleaned_stations_ids

        # Make sure other stations still exist
        assert trips[3].route.arrival_station.id in cleaned_stations_ids
        assert trips[0].route.departure_station.id in cleaned_stations_ids

        assert Notification.objects.filter(scenario=django_scenario).count() > 0


class RotationSplitTest(TransactionTestCase):
    def test_intermediate_depot_trip(self):
        """Insert some intermediate stops at depots and check if they are transformed"""
        django_scenario, simba_schedule, args = build_scenario()
        rotations = list(Rotation.objects.filter(scenario=django_scenario))

        # Mutate some trips so they have intermediate stops in depots
        rotation = rotations[1]
        trips = list(Trip.objects.filter(rotation=rotation).order_by("arrival_time"))
        assert (
            len(trips) > 2
        ), "The test needs a rotation with at least 3 trips, to properly test handling of intermediate depots stops"
        station = trips[0].route.arrival_station
        # First trip route ends up in depot
        station.charge_type = EnumChargeType.DEPOT
        station.save()

        station = trips[-1].route.departure_station
        # Last trip route starts up in depot
        station.charge_type = EnumChargeType.DEPOT
        station.save()

        # Intermediate trip route ends in depot, next one starts in depot
        station = trips[1].route.arrival_station
        # Last trip route starts up in depot
        station.charge_type = EnumChargeType.DEPOT
        station.save()
        # Split the rotations of the source but also notifiy the child
        # for testing passing the same scenario works
        assert Notification.objects.filter(scenario=django_scenario).count() == 0
        tasks.transform_depot_stations(django_scenario)

        # Refetch trips which should be updated
        trips = list(Trip.objects.filter(rotation=rotation).order_by("arrival_time"))

        assert Notification.objects.filter(scenario=django_scenario).count() > 0

        # Routes end in stations which are not of type depot anymore
        route = trips[0].route
        assert route.arrival_station.charge_type != EnumChargeType.DEPOT

        route = trips[-1].route
        assert route.departure_station.charge_type != EnumChargeType.DEPOT

        route = trips[1].route
        assert route.arrival_station.charge_type != EnumChargeType.DEPOT

        route = trips[2].route
        assert route.departure_station.charge_type != EnumChargeType.DEPOT


class SerializerTest(TransactionTestCase):
    def test_serializer(self):
        count_before = count_all_rows()
        django_scenario, unused_variable, unused_variable_2 = build_scenario()
        django_scenario.task_id = get_unique_task_id()
        django_scenario.save()
        tasks.run_toolchain_from_scenario(django_scenario, assign_vehicles=True)
        count_after = count_all_rows()
        count_delta = count_after - count_before
        print(f"Simulation Scenario added {count_delta} objects")

        # Load the scenario in the exporter
        exporter = ScenarioJSONImporterExporter()
        visit_all_scenario_queries(exporter, django_scenario)

        # Create json_data. This can be dumped and exported
        json_data = exporter.renderJSON()
        django_scenario.delete()
        # Make sure the db has the same status as before
        # exporter can load the json_data. Passing an InMemoryUploadedFile is also possible
        exporter.loads(json_bytes=json_data)

        # Objects data is flushed when loading json data
        assert exporter.object_data == dict()

        # Object Instances get recreated
        exporter.generate_instances()
        exporter.adjust_foreign_keys()
        exporter.bulk_create()
        exporter.create_many_to_many()
        # The exporter bulk creates objects.
        # To reset the postgres auto increment counter this command is called.
        core.deepcopy.reset_postgres_auto_increments([Scenario._meta.app_label])
        # Importing the scenario creates the same number of objects/rows as the exported scenario.
        assert count_delta == count_all_rows() - count_before


def count_all_rows() -> int:
    """Iterate over all ebustoolbox models and sum up the rows"""
    ebus_models = django.apps.apps.get_app_config("ebustoolbox").get_models()
    count = 0
    for model in ebus_models:
        current = model.objects.count()
        count += current
    return count


class ScheduleReaderTest(TestCase):
    @override_settings(DEBUG="True")
    @override_settings(LOG_LEVEL="DEBUG")
    def test_encodings(self):
        root = "ebustoolbox/static/ebustoolbox/examples/"
        files = [
            "trips_example_ansi.csv",
            "trips_example_utf-16-be-bom.csv",
            "trips_example_utf-8-bom.csv",
            "trips_example_utf-8.csv",
        ]
        count_trips = None
        for path in files:
            scenario = Scenario.objects.create(name="Test", task_id=get_unique_task_id())
            sr = SimbaScheduleReader(file_path=root + path)
            sr.write_to_db(scenario_id=scenario.id)
            if count_trips is None:
                count_trips = Trip.objects.filter(scenario=scenario).count()
            else:
                new_count = Trip.objects.filter(scenario=scenario).count()
                assert count_trips == new_count, f"{count_trips}/ {new_count}"
            scenario.delete()


class ZipValidationTest(SimpleTestCase):
    @override_settings(DEBUG="True")
    @override_settings(LOG_LEVEL="DEBUG")
    def test_zip_validation(self):
        # Test Exception raising for malformed zips
        # small dummy payload (~200 KB)
        # to large uncompressed
        payload_size = 100
        allowed_size = payload_size - 1
        payload = b"A" * payload_size
        prev = io.BytesIO()
        with zipfile.ZipFile(prev, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("payload.txt", payload)
            with self.assertRaises(ZipFileException):
                validate_zip(z, 99, allowed_size, 99)

        # To many files
        payload = b"A"
        prev = io.BytesIO()
        allowed_file_nr = 1
        with zipfile.ZipFile(prev, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for i in range(allowed_file_nr + 1):
                z.writestr(f"payload{i}.txt", payload)
            with self.assertRaises(ZipFileException):
                validate_zip(z, allowed_file_nr, 100, 99)

        # To deeply nested files
        payload = b"A"
        allowed_nesting = 2
        # recursively wrap previous zip
        for i in range(allowed_nesting + 1):
            new_buf = io.BytesIO()
            with zipfile.ZipFile(new_buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr(f"layer_{i-1}.zip", prev.getvalue())
            prev = new_buf

        with zipfile.ZipFile(prev, "r", compression=zipfile.ZIP_DEFLATED) as z:
            with self.assertRaises(ZipFileException):
                validate_zip(z, 99, 100, allowed_nesting)

        # test positive validation
        payload_size = 20
        payload = b"A" * payload_size
        allowed_file_nr = 3
        allowed_size = allowed_file_nr * payload_size
        allowed_nesting = 2
        prev = io.BytesIO()

        with zipfile.ZipFile(prev, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for i in range(allowed_file_nr):
                z.writestr(f"payload{i}.txt", payload)
        for i in range(allowed_nesting):
            new_buf = io.BytesIO()
            with zipfile.ZipFile(new_buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr(f"layer_{i-1}.zip", prev.getvalue())
            prev = new_buf

        with zipfile.ZipFile(prev, "r", compression=zipfile.ZIP_DEFLATED) as z:
            validate_zip(z, allowed_file_nr, allowed_size, allowed_nesting)
            with self.assertRaises(ZipFileException):
                validate_zip(z, allowed_file_nr - 1, allowed_size, allowed_nesting)
            with self.assertRaises(ZipFileException):
                validate_zip(z, allowed_file_nr, allowed_size - 1, allowed_nesting)
            with self.assertRaises(ZipFileException):
                validate_zip(z, allowed_file_nr, allowed_size, allowed_nesting - 1)


class EflipsImpactParameterTest(TestCase):
    """The rows and parameters the toolchain prepares for eflips-impact before it calculates."""

    def setUp(self):
        self.scenario = Scenario.objects.create(name="scenario", task_id=get_unique_task_id())
        self.battery_type = BatteryType.objects.create(
            scenario=self.scenario, specific_mass=6.0, chemistry="LFP"
        )
        self.vehicle_type = VehicleType.objects.create(
            scenario=self.scenario,
            name="Gelenkbus",
            name_short="AB",
            battery_type=self.battery_type,
            battery_capacity=350,
            charging_curve=[[0.0, 150], [1.0, 150]],
            opportunity_charging_capable=True,
        )
        # pick up the database defaults of the parameter columns
        self.scenario.refresh_from_db()
        self.vehicle_type.refresh_from_db()
        self.battery_type.refresh_from_db()

    def test_charging_point_types_take_the_values_of_the_costs_page(self):
        self.scenario.tco_parameters.update(
            {
                "useful_life_chargepoint_depot": 10,
                "procurement_cost_chargepoint_depot": 50000.0,
                "useful_life_chargepoint_opp": 12,
                "procurement_cost_chargepoint_opp": 250000.0,
                "cost_escalation_chargepoint": 0.03,
            }
        )
        self.scenario.save()

        tasks.ensure_charging_point_types(self.scenario)
        # a second simulation pass reuses the rows
        tasks.ensure_charging_point_types(self.scenario)

        charging_point_types = ChargingPointType.objects.filter(scenario=self.scenario)
        self.assertEqual(charging_point_types.count(), 2)
        depot = charging_point_types.get(name_short="DCS")
        self.assertEqual(
            depot.tco_parameters,
            {"useful_life": 10, "procurement_cost": 50000.0, "cost_escalation": 0.03},
        )
        opportunity = charging_point_types.get(name_short="OCS")
        self.assertEqual(opportunity.tco_parameters["procurement_cost"], 250000.0)

    def test_charging_point_types_keep_their_defaults_without_the_costs_page(self):
        tasks.ensure_charging_point_types(self.scenario)
        depot = ChargingPointType.objects.get(scenario=self.scenario, name_short="DCS")
        self.assertEqual(depot.tco_parameters["useful_life"], 20)

    def test_no_input_on_the_costs_page_stores_the_form_defaults(self):
        from .forms import ManualTcoForm
        from .views import store_default_tco_parameters

        initial = {name: field.initial for name, field in ManualTcoForm.base_fields.items()}
        store_default_tco_parameters(self.scenario)
        tasks.ensure_charging_point_types(self.scenario)

        self.battery_type.refresh_from_db()
        self.assertEqual(
            self.battery_type.tco_parameters["procurement_cost"],
            initial["procurement_cost_battery"],
        )
        self.assertGreater(self.battery_type.tco_parameters["procurement_cost"], 0)
        self.scenario.refresh_from_db()
        self.assertEqual(self.scenario.tco_parameters["insurance"], initial["insurance"])
        self.assertEqual(
            self.scenario.tco_parameters["cost_escalation_rate"]["general"],
            initial["pef_general"],
        )
        for name_short, kind in (("DCS", "depot"), ("OCS", "opp")):
            cpt = ChargingPointType.objects.get(scenario=self.scenario, name_short=name_short)
            self.assertEqual(
                cpt.tco_parameters["procurement_cost"],
                initial[f"procurement_cost_chargepoint_{kind}"],
            )
            self.assertGreater(cpt.tco_parameters["procurement_cost"], 0)

    def test_lca_parameters_follow_eflips_model_and_the_tco(self):
        self.vehicle_type.tco_parameters["average_electricity_consumption"] = 1.3
        self.vehicle_type.save()
        tasks.ensure_charging_point_types(self.scenario)

        tasks.ensure_lca_parameters(self.scenario)

        self.vehicle_type.refresh_from_db()
        parameters = self.vehicle_type.lca_parameters
        # emission factors from eflips-model, consumption and lifetime from the TCO
        self.assertIn("chassis_emission_factors_per_kg", parameters)
        self.assertEqual(parameters["average_consumption_kwh_per_km"], 1.3)
        self.assertEqual(
            parameters["vehicle_lifetime_years"], self.vehicle_type.tco_parameters["useful_life"]
        )
        self.battery_type.refresh_from_db()
        self.assertEqual(
            self.battery_type.lca_parameters["battery_lifetime_years"],
            self.battery_type.tco_parameters["useful_life"],
        )
        for cpt in ChargingPointType.objects.filter(scenario=self.scenario):
            self.assertEqual(
                cpt.lca_parameters["infrastructure_lifetime_years"],
                cpt.tco_parameters["useful_life"],
            )

    def test_a_failed_calculation_is_stored_for_the_result_page(self):
        # as if copied from a sizing scenario that calculated it
        self.scenario.lca_result = {"VEHICLE": 1.0}
        self.scenario.simba_options = {"modes": "sim"}
        self.scenario.save()

        def fail(scenario):
            raise ValueError("no empty_mass")

        tasks.store_impact_result(self.scenario, "lca", fail)

        self.scenario.refresh_from_db()
        self.assertIsNone(self.scenario.lca_result)
        self.assertEqual(self.scenario.simba_options["lca_error"], "ValueError: no empty_mass")
        self.assertEqual(self.scenario.simba_options["modes"], "sim")

        tasks.store_impact_result(self.scenario, "lca", lambda scenario: {"VEHICLE": 2.0})

        self.scenario.refresh_from_db()
        self.assertEqual(self.scenario.lca_result, {"VEHICLE": 2.0})
        self.assertNotIn("lca_error", self.scenario.simba_options)

    def _electrified_station(self, name, charge_type, amount_charging_places):
        return Station.objects.create(
            geom="POINT(0 0 0)",
            name=name,
            scenario=self.scenario,
            is_electrified=True,
            charge_type=charge_type,
            voltage_level=EnumVoltageLevel.VOLTAGE_MV,
            amount_charging_places=amount_charging_places,
        )

    def _stand(self, station, start_hour, end_hour, event_type=EventType.STANDBY):
        day = make_aware(datetime(2024, 1, 1))
        Event.objects.create(
            scenario=self.scenario,
            vehicle_type=self.vehicle_type,
            station=station,
            time_start=day + timedelta(hours=start_hour),
            time_end=day + timedelta(hours=end_hour),
            soc_start=0.5,
            soc_end=0.5,
            event_type=event_type,
            timeseries={"time": [], "soc": []},
        )

    def test_zero_charging_places_is_an_unelectrified_station(self):
        terminal = self._electrified_station("terminal", EnumChargeType.OPPORTUNITY, 0)
        depot = self._electrified_station("depot", EnumChargeType.DEPOT, 0)
        limited = self._electrified_station("limited", EnumChargeType.OPPORTUNITY, 2)

        tasks.unelectrify_stations_without_charging_places(self.scenario)

        terminal.refresh_from_db()
        self.assertFalse(terminal.is_electrified)
        self.assertIsNone(terminal.charge_type)
        depot.refresh_from_db()
        self.assertTrue(depot.is_electrified)
        limited.refresh_from_db()
        self.assertTrue(limited.is_electrified)

    def test_unlimited_charging_places_are_the_most_vehicles_standing_at_once(self):
        unlimited = self._electrified_station("unlimited", EnumChargeType.OPPORTUNITY, None)
        # two vehicles overlap from 9 to 10, whether charging or standing; the 10 to 11 event
        # starts as the 8 to 10 one ends and needs no place of its own
        self._stand(unlimited, 8, 10, EventType.CHARGING_OPPORTUNITY)
        self._stand(unlimited, 9, 11)
        self._stand(unlimited, 10, 11)
        limited = self._electrified_station("limited", EnumChargeType.OPPORTUNITY, 5)
        self._stand(limited, 8, 10)
        unused = self._electrified_station("unused", EnumChargeType.OPPORTUNITY, None)

        tasks.resolve_unlimited_charging_places(self.scenario)

        unlimited.refresh_from_db()
        self.assertEqual(unlimited.amount_charging_places, 2)
        limited.refresh_from_db()
        self.assertEqual(limited.amount_charging_places, 5)
        unused.refresh_from_db()
        self.assertIsNone(unused.amount_charging_places)


class EflipsModelSchemaTestCase(TransactionTestCase):
    """The Django models own the tables that eflips-model maps, and eflips-depot and the
    eflips-ingest ingesters read and write them directly. Check the migrated schema against the
    installed eflips-model, so that an eflips-model update that adds or changes a column fails
    here instead of inside a simulation."""

    @staticmethod
    def _kind(column_type) -> str:
        """A coarse, comparable category of a column type (reflected or declared)."""
        import geoalchemy2
        import sqlalchemy as sa
        from sqlalchemy.dialects import postgresql

        if isinstance(column_type, geoalchemy2.types._GISType):
            return "geometry"
        if isinstance(column_type, (postgresql.JSONB, sa.JSON)):
            return "json"
        if isinstance(column_type, sa.ARRAY):
            # Reflection does not report the number of dimensions
            return "array"
        if isinstance(column_type, sa.Boolean):
            return "bool"
        if isinstance(column_type, (sa.Interval, postgresql.INTERVAL)):
            return "interval"
        if isinstance(column_type, sa.DateTime):
            return "datetime"
        if isinstance(column_type, sa.Uuid):
            return "uuid"
        if isinstance(column_type, sa.Integer):
            return "int"
        if isinstance(column_type, (sa.Float, sa.Numeric)):
            return "float"
        # eflips-model's enums are stored as their names in Django's varchar columns
        if isinstance(column_type, (sa.String, sa.Text, sa.Enum)):
            return "text"
        return type(column_type).__name__

    def test_schema_matches_eflips_model(self):
        import eflips.model
        import sqlalchemy as sa

        engine = sa.create_engine(tasks.create_db_url())
        try:
            inspector = sa.inspect(engine)
            db_tables = set(inspector.get_table_names())
            problems = []
            for table in eflips.model.Base.metadata.sorted_tables:
                if table.name not in db_tables:
                    problems.append(f"missing table {table.name}")
                    continue
                db_columns = {c["name"]: c for c in inspector.get_columns(table.name)}
                for column in table.columns:
                    db_column = db_columns.get(column.name)
                    if db_column is None:
                        problems.append(f"missing column {table.name}.{column.name}")
                        continue
                    eflips_kind = self._kind(column.type)
                    db_kind = self._kind(db_column["type"])
                    if eflips_kind != db_kind:
                        problems.append(
                            f"{table.name}.{column.name} is {db_kind} ({db_column['type']}), "
                            f"eflips-model expects {eflips_kind} ({column.type})"
                        )
                    if (
                        column.nullable
                        and not column.primary_key
                        and not db_column["nullable"]
                        and db_column.get("default") is None
                    ):
                        problems.append(
                            f"{table.name}.{column.name} is NOT NULL without a database default, "
                            "but eflips-model may leave it empty"
                        )
                # eflips-model does not know Django-only columns, so it cannot fill them
                for name, db_column in db_columns.items():
                    if (
                        name not in table.columns
                        and not db_column["nullable"]
                        and db_column.get("default") is None
                    ):
                        problems.append(
                            f"{table.name}.{name} exists only in Django and is NOT NULL without a "
                            "database default, so rows written by eflips-model cannot be inserted"
                        )
        finally:
            engine.dispose()
        self.assertEqual(problems, [], "\n".join(problems))


@override_settings(SECURE_SSL_REDIRECT=False)
class RepetitionPeriodTestCase(TestCase):
    """The repetition period of the schedules for eflips-depot, chosen on the filter page."""

    def setUp(self):
        self.source = Scenario.objects.create(
            name="source", task_id=get_unique_task_id(), scenario_type=EnumScenarioType.SOURCE
        )
        self.mutation = Scenario.objects.create(
            name="mutation",
            task_id=get_unique_task_id(),
            scenario_type=EnumScenarioType.MUTATION,
            parent=self.source,
            simba_options={"modes": "sim"},
        )
        vehicle_type = VehicleType.objects.create(
            name="Bus",
            scenario=self.source,
            charging_curve=[[0.0, 150], [1.0, 150]],
            opportunity_charging_capable=True,
            battery_capacity=300,
        )
        self.rotation = Rotation.objects.create(
            name="rotation", scenario=self.source, vehicle_type=vehicle_type
        )
        depot = Station.objects.create(
            geom="POINT(0 0 0)",
            name="Depot",
            scenario=self.source,
            charge_type=EnumChargeType.DEPOT,
        )
        terminus = Station.objects.create(
            geom="POINT(1 1 1)", name="Terminus", scenario=self.source
        )
        self.route = Route.objects.create(
            name="route",
            scenario=self.source,
            departure_station=depot,
            arrival_station=terminus,
            distance=1000,
        )
        self.start = make_aware(datetime(2025, 3, 3, 4, 0))

    def add_trip(self, departure: datetime, arrival: datetime):
        Trip.objects.create(
            scenario=self.source,
            rotation=self.rotation,
            route=self.route,
            departure_time=departure,
            arrival_time=arrival,
        )

    def test_suggestion_from_the_span_of_the_trips(self):
        self.assertIsNone(tasks.suggest_repetition_period_days(self.source))
        # a one-day schedule with a night trip arriving after midnight
        self.add_trip(self.start, self.start + timedelta(hours=1))
        self.add_trip(self.start + timedelta(hours=23), self.start + timedelta(hours=25))
        self.assertEqual(tasks.suggest_repetition_period_days(self.source), 1)
        self.add_trip(self.start + timedelta(days=3), self.start + timedelta(days=3, hours=1))
        self.assertIsNone(tasks.suggest_repetition_period_days(self.source))
        # Monday 4:00 to the night from Sunday to Monday: a bit less than 7 days
        self.add_trip(self.start + timedelta(days=6), self.start + timedelta(days=6, hours=22))
        self.assertEqual(tasks.suggest_repetition_period_days(self.source), 7)

    def test_run_eflips_passes_the_repetition_period(self):
        cases = [
            ({}, None),
            ({"repetition_period_days": None}, None),
            ({"repetition_period_days": 1}, timedelta(days=1)),
            ({"repetition_period_days": 7}, timedelta(days=7)),
        ]
        for options, expected in cases:
            with self.subTest(options=options):
                self.mutation.simba_options = {"modes": "sim", **options}
                with (
                    patch("ebustoolbox.tasks.generate_optimal_depot_layout"),
                    patch("ebustoolbox.tasks.simulate_scenario") as simulate,
                ):
                    tasks.run_eflips(
                        self.mutation, delete_existing_depot=True, progress=MagicMock()
                    )
                simulate.assert_called_once()
                self.assertEqual(simulate.call_args.kwargs["repetition_period"], expected)

    def test_the_simulated_scenarios_take_the_choice_of_the_mutation(self):
        self.add_trip(self.start, self.start + timedelta(hours=20))
        self.mutation.simba_options["repetition_period_days"] = 1
        self.mutation.save()
        child = tasks.create_child_from_mutation(self.source, self.mutation)
        self.assertEqual(tasks.get_repetition_period(child), timedelta(days=1))

    def filter_url(self):
        return reverse("simba:filter_scenario", args=[self.mutation.task_id])

    def filter_data(self, repetition_period_days: str) -> dict:
        end = self.start + timedelta(days=1)
        return {
            "start-date": self.start.date().isoformat(),
            "start-time": self.start.time().isoformat(),
            "end-date": end.date().isoformat(),
            "end-time": end.time().isoformat(),
            "repetition_period_days": repetition_period_days,
        }

    # render the page without a collected staticfiles manifest
    @override_settings(
        STORAGES={
            **settings.STORAGES,
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
        }
    )
    def test_filter_page_preselects_the_suggestion_and_then_the_choice(self):
        self.add_trip(self.start, self.start + timedelta(hours=20))
        response = self.client.get(self.filter_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["simulation_parameters_form"]["repetition_period_days"].value(), 1
        )
        self.assertContains(response, '<option value="1" selected>', html=False)

        self.mutation.simba_options["repetition_period_days"] = None
        self.mutation.save()
        response = self.client.get(self.filter_url())
        self.assertIsNone(
            response.context["simulation_parameters_form"]["repetition_period_days"].value()
        )

    def test_filter_page_stores_the_choice_on_the_mutation(self):
        self.add_trip(self.start, self.start + timedelta(hours=20))
        for value, expected in [("7", 7), ("", None)]:
            with self.subTest(value=value):
                response = self.client.post(self.filter_url(), self.filter_data(value))
                self.assertRedirects(
                    response,
                    reverse("simba:vehicles", args=[self.mutation.task_id]),
                    fetch_redirect_response=False,
                )
                self.mutation.refresh_from_db()
                self.assertEqual(self.mutation.simba_options["repetition_period_days"], expected)
                self.assertEqual(self.mutation.simba_options["modes"], "sim")
