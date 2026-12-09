# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Template:
```
## [0.0.0] - Name of Release - 20YY-MM-DD

### Added
- [(#)]()
### Changed
- [(#)]()
### Removed
- [(#)]()
```


## [x.x.x] - Unreleased
### Changed
- [(#415)](https://github.com/rl-institut/django-simba/issues/415)
- Give the default vehicle types with diesel auxiliary heating (`*_Zusatzheizung`) their own consumption tables without the electric heating (at 18 km/h about 0.4 kWh/km less at 16 °C and 0.6 kWh/km less at -20 °C, equal from 22 °C on, since cooling stays electric), so that the diesel heating checkbox on the vehicles page changes the consumption. Before, they had the same table as the types without it. `load_consumption` links them by length and heating type; existing scenarios keep the tables they were created with

- [(#411)](https://github.com/rl-institut/django-simba/issues/411)
- Replace the consumption tables of the default vehicle types (7, 10, 12 and 18 m) with the Ji et al. (2022) regression for their masses, scaled to the measured consumption of BVG's articulated buses (the `JI2022_BVG_GN` table of eflips-x). The previous example tables overstated the winter consumption of the 12 m and 18 m buses about fourfold (e.g. 8.2 instead of 1.9 kWh/km for a 12 m bus at -12 °C and 18 km/h) and understated the 7 m bus in summer. `load_consumption` replaces the tables of the default scenario on the next start; existing scenarios keep the tables they were created with
- Plot the consumption curve on the vehicles page over the temperature range of the vehicle type's table (-20 to 40 °C for the default types) instead of -10 to 35 °C, and interpolate tables on a regular grid multilinearly like SimBA's lookup in the simulation. The Delaunay interpolation used before split the grid cells arbitrarily and gave the curve dips and kinks

- [(#125)](https://github.com/rl-institut/django-simba/issues/125)
- Run the Django tests in CI with Python 3.11, 3.12 and 3.13
- Add legacy-cgi for Python 3.13, since coreapi (required by djangorestframework-mvt) imports the removed cgi module

- [(#408)](https://github.com/rl-institut/django-simba/issues/408)
- Retry failed requests of the result page charts (e.g. after a worker timeout) instead of leaving them empty until a page refresh
- Wait for the statistics, SoC histogram and rotation table requests before marking the result page as loaded
- Avoid NaN in the result statistics, which made the JSON response invalid
- Raise the gunicorn worker timeout to 120 s, configurable with GUNICORN_TIMEOUT

- [(#407)](https://github.com/rl-institut/django-simba/issues/407)
- Show the plot of critical rotations by distance in the results again
- The dist_histogram endpoint (and its JSON export) now uses the language independent keys "not_critical" and "critical" instead of translated names; the template translates them

- [(#186)](https://github.com/rl-institut/django-simba/issues/186)
- Remove the unreachable legacy MinimalMapengineView, its URL and its templates (minimal_mapengine.html, components/layer_box.html, components/layer_button.html in the root templates folder). The map in the results page uses the ebustoolbox templates

- [(#410)](https://github.com/rl-institut/django-simba/issues/410)
- Stations imported with the VDV and BVG-XML ingesters that are not electrified are no longer electrifiable by default, matching CSV uploads. Previously they showed up as "Automatisch" (optimizer stations) although no electrification is the default (also fixes #345)

- [(#412)](https://github.com/rl-institut/django-simba/issues/412)
- Fix deleting scenarios from the dashboard outside Firefox (event.originalTarget is Firefox-only)
- Warn that deleting an uploaded source also deletes all its variants
- Deleting a scenario requires login and POST; scenarios without manager can only be deleted by staff

- [(#144)](https://github.com/rl-institut/django-simba/issues/144)
- Make file paths independent of the working directory (map styles folder, example and static files, MEDIA_ROOT)
- get_static_file_path always returns the absolute path in the app static folder. Behaviour change: in production (DEBUG=False) the SimBA optimizer now uses default_optimizer.cfg instead of the built-in SimBA defaults, and the default example files are found
- MEDIA_ROOT is now an absolute path relative to BASE_DIR, fixing zip downloads of scenarios

- [(#406)](https://github.com/rl-institut/django-simba/issues/406)
- Prefix DJANGO_HOST_URL with https:// if it has no scheme, so links in registration e-mails are clickable
- Document DJANGO_HOST_URL and the EMAIL_* settings in the README

- [(#240)](https://github.com/rl-institut/django-simba/issues/240)
- Set the package license in pyproject.toml to MIT, matching LICENSE
- Note the AGPL-3.0 dependencies in the License section of the README

- [(#424)](https://github.com/rl-institut/django-simba/pull/424)
- Update eflips-model to 11.5.0, eflips-depot to 4.20.5, eflips-eval to 1.11.0, eflips-ingest to 2.5.0, eflips-impact to 2.1.2, and with them eflips-opt 2.1.1 and eflips-schedule-rust 3.2.0. A new test checks the migrated database schema against the installed eflips-model
- **Breaking:** the elevation API's base URL is now set as `SIMBA_ELEVATION_URL` instead of `OPENELEVATION_URL`. eflips-ingest's importers read the same variable and ask django-simba's elevation API first; eflips-model reads `OPENELEVATION_URL` as an OpenElevation server, which this API is not
- [(#419)](https://github.com/rl-institut/django-simba/pull/419)
- Fix elevation API data import: use the 2020 DGM200 gridascii release as default source (the current release is only available as GeoTIFF), do not keep an empty Elevation entry after a failed download, and use the WGS84 raster directly after the first import. Coordinates west or north of the elevation data returned wrong elevations instead of an error
- Add missing installation steps to the README (load_consumption, compilemessages, tailwind install) and document the MapTiler key and elevation data
- Restructure and simplify the README

- [(#292)](https://github.com/rl-institut/django-simba/pull/292)
- Overall design update
- Hide stations table by default for better UX


- [(#323)](https://github.com/rl-institut/django-simba/pull/323)
A new Scenario Type has been introduced, called SOURCE_FILE. After uploading a source, the source is deepcopied, and inserted as a parent of the SOURCE scenario. This happens after functions which fix zero duration or zero distance trips and creating opp stations at depots when needed. This source_file scenario should never be mutated. The SOURCE scenario is now mutable by a filter_scenario view, which permanently removes rotations/stations/lines. This is only possible as long as there are no other children of this scenario.

- [(#299)](https://github.com/rl-institut/django-simba/pull/299)
Progress bars get a static id so transitions using htmx work properly
Allow running toolchain without parent
Fix duplicated Notifications
Give consumption plot on vehicles.html some padding
Add most Models to the admin panel
Create a new ScenarioType 'PUBLIC_DATA'
Scenarios of type PUBLIC_DATA can be selected to be used as a data source

- [(#263)](https://github.com/rl-institut/django-simba/pull/263)
 - Added transform_zero_duration_trips function
   - Detects and merges trips/routes with zero duration or distance.
   - Creates new merged stations when inconsistent trips occur.
   - Updates related routes and trips to use merged stations.
   - Deletes problematic trips and orphaned routes.
   - Generates warnings in parent and child scenarios about auto-generated merged stations.

- [(#256)](https://github.com/rl-institut/django-simba/pull/256)
- Run extreme/sizing and default scenario consecutively.
- default scenario is a copy of the extreme scenario with the results of the station optimization and other parameters.
- Depot Layout is not yet copied over
- Default scenario skips station optimization

- [(#255)](https://github.com/rl-institut/django-simba/pull/255)
- Change the depot input with two possible forms per depot
  - Enable automatic depot configuration with a default charge power
  - Enable custom depot configuration with cleaning duration, cleaning slots, shunting duration and shunting slots and a VehicleType dependent areas specifying charging point numbers and charging power.


- [(#246)](https://github.com/rl-institut/django-simba/pull/246)
- Update the database structure to match the one of eflips-model v10.0.0

- [(#211)](https://github.com/rl-institut/django-simba/pull/211)
- Do not allow intermediate stops at depot stations
- Scenarios which have intermediate stops at depot stations are transformed during schedule creation.
  - Intermediate trips to or from depots are transformed by arriving or departing from a depot station duplicate, which is of type opportunity station. The station is set to not electrified but electrifiable by default and can be adjusted via the station input page.
  - A depot station is only duplicated once, so multiple routes will use the same opportunity station
  - If a route is used by multiple trips, and at least one trip is the first or last trip of a block the route is duplicated. In this case intermediate trips will reference the route which starts or ends at the opportunity station of a depot. The first and last trip can still reference routes which start or end at the depot.
- Add notification model
- Notify the user by adding a notification bar to the wizard which shows notifications if they exists
  - Notifications are categorized into error, warning and info
  - Notifications can be used to show problems during simulations like unstable simulations or delayed trips
 - eFlips is updated to the current version
 - A consolidation run can apply charging strategy to the eflips charging events.
  - For now only scenarios are supported with a depot wide setting for the maximum charging power per charging point or the charging strategy is ambivalent to the maximum charging power.

- [(#244)](https://github.com/rl-institut/django-simba/pull/244)
- Add a second Temperature input to the vehicles page
- Add a second Consumption to the each vehicle type
- Simulate two scenarios with each consumption using each temperature or a user defined constant consumption
  - This should be used to differentiate between the sizing of depot, vehicles and infrastructure and the usual energy consumption on average days
- Dieselheating is moved to an extra checkbox on the vehicle page
  - The dropdown is cleaned from vehicletype names including 'Zusatzheizung'
  - The checkbox can be activated if two vehicle types exist with the same name only differing in the suffix "_Zusatzheizung" from the default
  - Depending on the state of the checkbox the used vehicle type switches between these two vehicle types.
  - This means default vehicle types of the default scenario must be **uniquely** named.
- Temperatures data can be [imported](https://github.com/rl-institut/django-simba?tab=readme-ov-file#temperatures)

### Changed
- [(#237)](https://github.com/rl-institut/django-simba/pull/223)
- Added content as placeholder to the home page
- Worked on design details

## [x.x.x] - Unreleased
### Changed
- [(#243)](https://github.com/rl-institut/django-simba/pull/243)
- The website supports basic translation.
```terminal
django-admin makemessages -a
django-admin compilemessages
```
- For now the language is set via a cookie when calling "de" or "en" as LANGUAGE_ABBREVIATION
`
/set_lang/LANGUAGE_ABBREVIATION
`

### Changed
- [(#242)](https://github.com/rl-institut/django-simba/pull/242)
- Updated station and depot icons on map

### Changed
- [(#239)](https://github.com/rl-institut/django-simba/pull/239)
- Improved comparison table layout

### Changed
- [(#223)](https://github.com/rl-institut/django-simba/pull/223)
- Dash app is removed completely from website
  - Visualization now uses [echarts.js]( https://echarts.apache.org/en/index.html)

### Changed
- [(#220)](https://github.com/rl-institut/django-simba/pull/220)
- SimbaScheduleReader determines encoding via charset_normalizer
- Uses this encoding to read files to database

### Changed
- [(#161)](https://github.com/rl-institut/django-simba/pull/161)
- Fixes #159
- Introduces new app for getting BusSystem Related Data called "data_scrapers"
- Further Information can be found here
    - [ReadMe](https://github.com/rl-institut/django-simba/tree/dev?tab=readme-ov-file#data_scrapers)


### Changed
- [(#152)](https://github.com/rl-institut/django-simba/pull/152)
- Fixes issues with plotting when simulation is not finished

### Changed
- [(#151)](https://github.com/rl-institut/django-simba/pull/151)
- Fixes #147
Fixes #145
- Changes proposed in this pull request:

    - Scenario handling is changed in the following way using the Wizard:

    - Raw Scenario is created through a ScheduleReader

    - Wizard: Saves Mutations of this scenario to a child scenario/ MutationScenario

    - Links are stored between the Raw Scenario and the mutation scenario, e.g. VehicleType 5 of RawScenario will be mutated by VehicleType 6 by the mutation Scenario

    - During Simulation a deepcopied RawScenario will be mutated by the Mutation scenario. This is a child Scenario of the Mutation Scenario.

- MutationScenarios can be copied by calling _simba/copy/_{_task_id_}



### Changed
- [(#124)](https://github.com/rl-institut/django-simba/pull/108)
- Make Area.VehicleType nullable (a None VehicleType represents "any").



## [x.x.x] - Unreleased
### Changed
- [(#108)](https://github.com/rl-institut/django-simba/pull/108)
- Add depot input page
- Add new default vehicle types
-
- [(#97)](https://github.com/rl-institut/django-simba/pull/97)
- Updates SimBA and eflips-ingest
- Implement VDV Ingester of eflips-ingest
- Properly populate scenario.simba_options with values after every call of a ScheduleReader
- Implement local elevation_api with similar spec to openelvation_api
  - Calling the API the first time will download the necessary dgm200m files
- Secure this API with an optional token DJANGO_ELEVATION_TOKEN in .env
  - In this case, a request must contain the key "token" with the given value
- Pass prints to logger instead
- Add default_optimizer.cfg file
- Add apply button for filtering vehicles in plots
- Fix issue with result cache for plotting




### Changed
- [(#98)](https://github.com/rl-institut/django-simba/pull/98)
- Fixed issuses from PR#76
- Fixed and added plots
- translation of plots and labels
- more readable Bus IDs


### Changed
- [(#93)](https://github.com/rl-institut/django-simba/pull/93)
- Database depot stations get electrified with default values if running the toolchain, if they are not previously electrified
- Fixes Issue with large charging powers leading to missing charge events
- Fixes issue with vehicle naming when plotting
- Allows missingimage warning of maplibre during testing

Optimizations
- SimBA scenario simulation is sped up by using a greedy SpiceEV simulation mode.
- EventOutput generation is sped up by using optimized querys and data structure

Features
- Added the Mode station_optimization_single_step which runs a single step of the station optimization, i.e. electrifies a single station with the highest potential.
- run_simba_scenario can now be used to run simba with a defined database scenario. A database url can be used to use a non-default django database
- Scenarios are now deepcopied before being simulated, and the deepcopy is added as parent. This gurantees a non mutated scenario is stored in the database, while the original scenario can be changed, e.g. stations can be electrified
- An option has been introduced to simulate the root parent scenario of a given scenario. In this case a child scenario is created. This feature is still work in progress


### Changed
- [(#95)](https://github.com/rl-institut/django-simba/pull/95)
- Add support for email backends, including Microsoft Exchange with self-signed certificates.

- [(#87)](https://github.com/rl-institut/django-simba/pull/87)
- Add a working (dummy for now) eflips-ingest ingester and the code around it.
- Change the models to use db_default values for compatibility with eflips-model

- [(#62)](https://github.com/rl-institut/django-simba/pull/62)
- `Scenario.created` is now a datebase default timestamp if no client side timestamp is given
  - Django will continue supplying the default timestamp to no break compatibility with existing migrations
- Fixed issue regarding failing local tests when sql-sequence resetting

- [(#88)](https://github.com/rl-institut/django-simba/pull/88)
- Fixes Issue where soc timeseries in events contained null/none values
- Fixes Issue with missing events
- Fixes Issue with unsorted trips from database
- Fixes Issue with SimBA being dependent on Vehicle Naming
- Speeds up reading Trips and Rotations from Database
- Remove tests without celery
- Error Propagation from celery is now turned on via default, if celery is in task_always_eager mode

- [(#82)](https://github.com/rl-institut/django-simba/pull/82)
- Fixed proper file deletion after reading the files using a ScheduleReader
- Added DJANGO_LOCAL_DEVELOPMENT=True setting to .env. Used if security features needed for production should be disabled.
- Override settings for tests so they run through

### Added
- [(#81)](https://github.com/rl-institut/django-simba/pull/81)
- Implements new frontend workflow
- SimBA schedule reader sets depots
- Add consumption to default VehicleTypes
- Combine _run_ebus_toolchain and _celery_run_ebus_toolchain

- [(#79)](https://github.com/rl-institut/django-simba/pull/79)
- Implements an abstract class of ScheduleReader which allows importing of different Schedule Types like SimBA, GTFS or VDE
- Implements a Progressbar with a Progress model
- Adds files for Front-End workflow

- [(#80)](https://github.com/rl-institut/django-simba/pull/80)
- Bump eflips-depot dependency to v3
- Add depot.station field to django model
- Fix test cases that are failing on py3.12 due to deprecations

- [(#60)](https://github.com/rl-institut/django-simba/pull/60)
- Adds loop over different toolchain modes
- Station-optimization is turned on per default
- Removes simba.report from loop and moves it to a single post processing call
- Missing: Frontend Implementation of choosing Modes

- [(#67)](https://github.com/rl-institut/django-simba/pull/67)
- run_simba_from_scenario and run_toolchain_from_scenario get keyword argument to assign vehicles to rotations using the
  simba naming convention.
- set delete_existing_depots=True in eflips depot generator
- Running a finished Scenario is now possible
- Running a Scenario with missing vehicle_assignments is now possible by setting assign_vehicles=True

- [(#57)](https://github.com/rl-institut/django-simba/pull/57)
- Add consumption model
  - Consumption model looks up consumption multidimensional input conditions. Nearest and Interpolation Lookup is
    possible
- Consumption models can be separated from a scenario to allow generic consumption table storage
- Vehicle type can have a numeric consumption or a foreign key to a consumption table
- Change example trips.csv, so rotations can share a single vehicle
- Give example vehicles a file reference to a consumption file
- Input form: Rename vehicle_types to vehicle_types_path
- Input form: Add consumption_path. For now only a single file is possible in the frontend, but no backend limitation
  exists

- [(#58)](https://github.com/rl-institut/django-simba/pull/58)
- Upgrade to maplibre 4.0.2
- Upgrade to django-mapengine 0.18

- [(#55)](https://github.com/rl-institut/django-simba/pull/55)
- Add deepcopy function to 'core'
- Test deepcopy
- Add simba and toolchain call with a scenario as input.
  - Scenarios are not purged of their events. This can lead to side effects
  - Toolchain contains a depot generation which fails if the scenario has a depot associated with it already
- Add a basic filter to run trip data which contains false data
  - duplicate departure or arrival times are handled by removing trips
  - rotations which do not start at the depot are removed
- Add some timing prints of function blocks. Should be moved to a logger at some point
- Add vehicle counting to make db schedule consistent

- [(#54)](https://github.com/rl-institut/django-simba/pull/54)
- Updates project dependencies to eflips-depot 2.0
- Closes [(#53)](https://github.com/rl-institut/django-simba/issues/53). Fix SoC plotting

- [(#48)](https://github.com/rl-institut/django-simba/pull/48)
-  Update poetry.lock to import fixed eflips-depot.
- use the new generate_depot_layout() method.
- Update Simba Version
- SimBA does not create 0 Duration Events anymore
- SimBA does not create events past the last trip. The last event is always a driving event.
- SimBA reads Rotation Start SOCs from the Database-Event before rotation departure.
  - In some cases there is no event.
  - Vehicle renaming is handled in django. Might need an overhaul later.
  - Unused vehicles get deleted by django
- Fix tests by using other TestCase
  - Add temperatures to testing if db and "normal" version are the same

- [(#45)](https://github.com/rl-institut/django-simba/pull/45)
- Eflips-depot is currently turned off in the toolchain, since it breaks testing
- Changed the type of datetimes and data to arrayfields
- Temperatures or other values can now be easily interpolated or looked up
- Test file for temperatures uploaded
- Add bootstrap4 to requirements
- Generate vehicles with the same name as SimBA
- Fix Popups of map stations
- Make dash_app a separate app
- Implement a few basic filterable plots.
- Use "Agg" as matplotlib backend. If problems arise on your machine, the backend will be moved to the env variables.
- Make geom for Stations nullable
- Use PyPi install of eflips-depot
- remove vehicle properties as deprecated
- Write VehicleEvents from SimBA
- Add a dockerfile and a docker compose to run project as docker locally

- [(#40)](https://github.com/rl-institut/django-simba/pull/40)
- Expands the database according to discussed specifications.
- Add VehicleClass for Eflips Depot Simulations.
- Update task functions with new database models
- Add Temperatures Model to store temperatures
  - Add tests
- Add functionality to interpolate between datetimes
- Expand tests, so version with and without eflips are included
- SimBA only calculates the consumption of a single vehicle type, i.e. one type per rotation.

- [(#38)](https://github.com/rl-institut/django-simba/pull/38)
- Expands the database according to discussed specifications.
- Removes VehicleClass from SIMBA algorithm, meaning, only a single VehicleType will be run per rotation.
- Adjusts tests accordingly
- Refactoring of the objects_digger used to compare complex objects using their primitive base / leaf types
- Added functionality to turn of eflips in the basic toolchain
  - .env file now makes use of an optional setting EFLIPS_USE=False. The default value for this setting is True, so the standard behavior does not change

- Added the feature to read the database and generate a SimBA Schedule from the database.
- Added tests to check that scenarios from the database are generating the same results as default simulations.
- Added function save_and_simulate() with default behavior of running a simulation.

- [(#29)](https://github.com/rl-institut/django-simba/pull/29)The generated input for eflips gets the database ID of the vehicle_type instead of the simba specific name of the vehicle type
- Output for eflips also generates consumption of opportunity chargers on depot rotations without opportunity charging.
- vehicle_class is read by django. Depot rotations are run with each vehicle type of the vehicle_class
- Adjusted vehicle_class to be many-to-many relation with vehicle_type
- simba.rotation now contains a vehicle_class, which can be read by defining a vehicle_type list instead of a single vehicle type with ";" as seperator, eg. ,AB;SB, instead of ,AB,. The default vehicle_type in case of a list is the first vehicle_type of this list

- [(#26)](https://github.com/rl-institut/django-simba/pull/26) Added dev tools for consistent formatting
- [(#35)](https://github.com/rl-institut/django-simba/pull/35) Basic toolchain implements eflips and SimBA communication
