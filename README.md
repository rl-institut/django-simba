# WeBus (django-simba)

## What does it do?

WeBus is a web platform for planning the electrification of bus systems. Users upload their schedule data, choose vehicle types and simulate the electric bus fleet. WeBus

- checks whether the fleet can run with depot charging only, or whether opportunity charging on the route is needed. For opportunity charging, it electrifies as few terminal stops as possible.
- optimizes the vehicle schedule to reduce the number of vehicles needed.
- estimates the total cost of ownership, so scenarios can be compared.
- shows the results in charts and on a map.

The simulation uses [SimBA](https://github.com/rl-institut/SimBA) and [eFLIPS-Depot](https://github.com/mpm-tu-berlin/eflips-depot).

## Installation

### Prerequisites

1. Clone this git repository (or [download a specific release](https://github.com/rl-institut/django-simba/releases))
    ```bash
    git clone git@github.com:rl-institut/django-simba.git
    ```
2. Python 3.13 (recommended, also used by the Docker images); 3.11 and 3.12 are supported as well
3. GDAL
    - Linux: via the system's package manager (e.g. `apt install gdal-bin` on Ubuntu)
    - macOS: via [Homebrew](https://brew.sh/) (`brew install gdal`)
    - Windows: via [OSGeo4W](https://trac.osgeo.org/osgeo4w/) (select the `gdal` package)
4. GNU gettext, to compile the translations
    - Linux: `apt install gettext`, macOS: `brew install gettext`, Windows: see the [Django docs](https://docs.djangoproject.com/en/5.2/topics/i18n/translation/#gettext-on-windows)
5. [Node.js](https://nodejs.org/) with npm, for the Tailwind CSS tooling
6. PostgreSQL with PostGIS
    - Download [PostgreSQL](https://www.postgresql.org/download/) and [PostGIS](https://postgis.net/documentation/getting_started/), or use your system's package manager (e.g. `apt install postgresql postgis`)
    - The database user needs superuser privileges: the migrations create the PostGIS extensions (including `postgis_raster`, used by the elevation API), and the tests create and delete test databases.
    - Example for creating a user and a database (Linux):
      ```bash
      sudo -u postgres psql -c "CREATE ROLE simba LOGIN SUPERUSER PASSWORD 'YOUR_PASSWORD';"
      sudo -u postgres psql -c "CREATE DATABASE simba OWNER simba;"
      ```
7. [Redis](https://redis.io/) (recommended), for caching and as Celery broker and result backend. Linux: `apt install redis-server`, macOS: `brew install redis`. Without Redis, caching is skipped.
8. [poetry](https://python-poetry.org/docs/#installation)
9. Install the dependencies:
    ```bash
    poetry install            # users
    poetry install --with dev # developers
    ```

### Configuration (`.env`)

Django reads its settings from a `.env` file in the repository root. It is not part of the repository. Create it with:
```text
DJANGO_SECRET_KEY=INSERT_YOUR_KEY_HERE
DJANGO_DEBUG=True
DJANGO_SETTINGS_MODULE=ebusdjango.settings
# Set to True for local development. It disables production security features (HTTPS redirect, secure cookies, HSTS).
DJANGO_LOCAL_DEVELOPMENT=True
# Replace with your own database info
DATABASE_URL=postgis://YOUR_DB_USERNAME:YOUR_PASSWORD@localhost/YOUR_DB_NAME
# If no admin user exists in the database, the first `migrate` creates the user "admin" with this password
DJANGO_ADMIN_PASSWORD=SOME_ADMIN_PASSWORD
# Redis URL for caching. Can be the same as the Celery broker URL.
REDIS_URL=redis://127.0.0.1:6379
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379
# Run Celery tasks synchronously in the Django process. In this case, no Celery worker and no CELERY_BROKER_URL are needed.
CELERY_TASK_ALWAYS_EAGER=True
# CELERY_BROKER_URL=redis://127.0.0.1:6379
# Map base layer, see "MapTiler key" below
TILING_SERVICE_TOKEN=GET_YOUR_TOKEN_THROUGH_MAP_TILER
TILING_SERVICE_STYLE_ID=basic-v2
# Elevation API, see "Elevation data" below. The token is part of the URL and can be any random string.
DJANGO_ELEVATION_TOKEN=YOUR_ELEVATION_TOKEN
SIMBA_ELEVATION_URL=http://127.0.0.1:8000/elevation_api/YOUR_ELEVATION_TOKEN
# Used for links in emails
DJANGO_HOST_URL=http://127.0.0.1:8000
```
- Generate a secret key with `python -c "import secrets; print(secrets.token_urlsafe(50))"`.
- **Do not commit passwords to GitHub.**
- Environment variables of your shell take precedence over `.env`. If your shell exports e.g. `DATABASE_URL` or `DJANGO_SECRET_KEY` (for example for another project), unset them before running Django, e.g. `env -u DATABASE_URL poetry run python manage.py runserver`.

#### Celery
With `CELERY_TASK_ALWAYS_EAGER=False`, tasks run in a separate Celery worker and need a [broker](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/index.html), set in `CELERY_BROKER_URL`.
- Redis: `CELERY_BROKER_URL=redis://127.0.0.1:6379`
- [RabbitMQ](https://www.rabbitmq.com/): install with `apt install rabbitmq-server`. Use the guest user or add one:
    ```bash
    rabbitmqctl add_user $user $password
    rabbitmqctl set_permissions -p / $user ".*" ".*" ".*"
    ```

`CELERY_TASK_RESULT_EXPIRES` sets how long results are stored, in seconds (default: 1 day).

#### MapTiler key
The map base layer is loaded from [MapTiler](https://www.maptiler.com/). Without a key, the maps show no background.
1. Create a (free) account at [cloud.maptiler.com](https://cloud.maptiler.com/) and copy your key from "API keys".
2. Set `TILING_SERVICE_TOKEN` in `.env`. `TILING_SERVICE_STYLE_ID` selects the [map style](https://cloud.maptiler.com/maps/) (e.g. `basic-v2`, `streets-v2`).
3. Restart the Django server (and the Celery worker, if used). The key is only read on startup; neither migrations nor `collectstatic` are needed.
    - With docker compose, `.env` is mounted into the container: `docker compose restart web` is enough.
    - With docker without compose, `.env` is copied into the image during the build: rebuild the image.

#### Elevation data
When a schedule is uploaded, the elevations of the stations are looked up via the elevation API under `SIMBA_ELEVATION_URL`. This API is served by django-simba itself, so `SIMBA_ELEVATION_URL` has to point to the running server and contain the `DJANGO_ELEVATION_TOKEN`. The eflips-ingest importers read the same variable and ask this API first.
- On the first lookup, the digital elevation model DGM200 of the [BKG](https://gdz.bkg.bund.de/) (about 24 MB) is downloaded to `MEDIA_ROOT` and imported into the database. This takes a few seconds.
- The source can be changed with `ELEVATION_SOURCE_URL`. It has to be a gridascii zip containing `dgm200.utm32s.gridascii/dgm200/dgm200_utm32s.asc` and `.prj`. The default is the 2020 release, since newer releases are only available as GeoTIFF.
- To import the data again, delete the downloaded files in `MEDIA_ROOT` and the stored raster, e.g. via `python manage.py shell -c "from elevation_api.models import Elevation; Elevation.objects.all().delete()"`, and restart the server.
- Test the API in the browser: `http://127.0.0.1:8000/elevation_api/YOUR_ELEVATION_TOKEN/api/v1/lookup/?locations=52.5219,13.4132|48.1374,11.5755`

#### Production / e-mail
For a production deployment, set the public URL of the server and an SMTP server in `.env`:
```text
DJANGO_HOST_URL=https://your.domain
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.your.domain
EMAIL_PORT=587
EMAIL_HOST_USER=webus@your.domain
EMAIL_HOST_PASSWORD=secret
```
- `DJANGO_HOST_URL` is the public URL used for links in e-mails, e.g. registration. Without a scheme, `https://` is assumed.
- Without `EMAIL_BACKEND`, e-mails are only written to the console. `EMAIL_HOST_USER` is also the sender address, and TLS is always on. For Exchange servers with missing or self-signed certificates, use `EMAIL_BACKEND=core.email.NoCheckEmailBackend`.

### Set up Django
Run the commands inside the virtual environment, e.g. prefixed with `poetry run`.
1. Set up the database: `python manage.py migrate`. This also creates the user `admin` (password `DJANGO_ADMIN_PASSWORD`) and the default scenario with the default vehicle types. Add further admin accounts with `python manage.py createsuperuser`.
2. Load the consumption tables of the default vehicle types: `python manage.py load_consumption`
3. Compile the translations: `python manage.py compilemessages --ignore=.venv` (`--ignore` skips the packages inside an in-project virtual environment)
4. Install the Tailwind dependencies: `python manage.py tailwind install`
5. Only with `DJANGO_DEBUG=False`: collect the static files with `python manage.py collectstatic`

### Installation with Docker
Install [Docker](https://docs.docker.com/engine/install/). On Ubuntu, [uninstall old versions](https://docs.docker.com/engine/install/ubuntu/#uninstall-old-versions) first; if the repository install fails, [install from a package](https://docs.docker.com/engine/install/ubuntu/#install-from-a-package). On Windows, see [Docker Desktop with WSL](https://docs.docker.com/desktop/wsl/). Run all commands in the repository root.

#### With docker compose
Set the hosts in `.env` to the services in `docker-compose.yml`:
```text
DATABASE_URL=postgis://myprojectuser:1234@my-docker-postgres:5432/mydb
CELERY_BROKER_URL=redis://my-docker-redis:6379/0
DJANGO_LOCAL_DEVELOPMENT=True
```
Build and start the containers, including the database:
```bash
sudo docker compose up
```
django-simba is then available under http://127.0.0.1:8000/. The repository is mounted into the container, so changes in the source code and templates are applied live.

- Stop and remove the containers: `sudo docker compose down`
- Rebuild after dependency changes: `sudo docker compose up --build`
- For a production deployment, also set `DJANGO_HOST_URL` and the e-mail settings, see [Production / e-mail](#production--e-mail).
- The database is stored in the volume `postgres_data` and kept when the containers are removed. List volumes with `sudo docker volume ls`, remove one (with the containers stopped) with `sudo docker volume rm VOLUME_ID`.

#### Without compose
No volume is used: the database is lost when the PostGIS container is removed.
1. Create a network for PostgreSQL and Django:
    ```bash
    docker network create mynetwork
    ```
2. Run PostGIS in this network:
    ```bash
    sudo docker run --name my-docker-postgres -e POSTGRES_PASSWORD=1234 -e POSTGRES_USER=myprojectuser -e POSTGRES_DB=mydb -d --network=mynetwork postgis/postgis
    ```
3. In `.env`, use the container name as database host:
    ```text
    DATABASE_URL=postgis://myprojectuser:1234@my-docker-postgres:5432/mydb
    ```
4. Build the image. It uses the `.env` present at build time.
    ```bash
    sudo docker build -t django-simba .
    ```
5. Run it in the network (add `-d` to run it detached); stop it with `sudo docker stop CONTAINER_ID`:
    ```bash
    sudo docker run -p 8000:8000 --network=mynetwork django-simba
    ```

## Usage

### Running
1. Only if `CELERY_TASK_ALWAYS_EAGER=False`: start a Celery worker in another terminal: `celery -A ebusdjango worker -l info`
    - On macOS, `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` before the command may be necessary.
2. Run the server: `python manage.py runserver`. The website is available under http://127.0.0.1:8000/

### Public data scenarios
Admins can provide scenarios that users can run without uploading data.
1. Log in as superuser.
2. Upload a scenario, either the standard way (trips.html) or via the scenario tree import.
    - If the tree does not contain a mutation scenario, create one: in the "Szenarien" tab, click "Variante Erstellen" and filter it with the "Simulationsfilter" wizard.
3. In the admin panel, select the mutation scenario and make it a `PUBLIC_DATA` scenario.

### Admin panel
Most models are available in the admin panel. To filter, add a query to the model URL, e.g.
```
vehicletype/?battery_capacity__gte=500&name__contains=MyVehicleType
```

### Temperatures
WeBus uses DWD data to help users choose a scenario temperature. It searches the weather station closest to the scenario centroid that has enough data, and compares the user input to its historical data.

The data is not filled in automatically. Admins upload it via `/temperatures/import/`. The file is a zip with **hourly**, **historical** **air_temperature** data from the [DWD](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/air_temperature/historical/):
```filesystem
TU_Stundenwerte_Beschreibung_Stationen.txt
stundenwerte_TU_00003_19500401_20110331_hist.zip
...
```
Temperature fetching is cached if `REDIS_URL` is set.

### Station search (`data_scrapers`)
Finds bus stops by name, using a local database.
- Admin areas from level 4 (Bundesland) to 8 (Gemeinden) for Germany are queried hierarchically. Each bus stop is related to the highest admin area found, up to level 8, since not every location is part of a level 8 area.
- Map: `/data_scrapers/stations/map/?search_stations=S%2BU Alexanderplatz/Memhardstraße`
- API (returns JSON): `/data_scrapers/stations/api/?search_stations=S%2BU Alexanderplatz/Memhardstraße`
    - Separate multiple stations with `|`.
    - `&filter=true` tries to identify each station uniquely (default: `false`). Examples:
        - `?search_stations=Alexanderplatz` finds multiple Alexanderplatz stops in Germany.
        - `?search_stations=Alexanderplatz&filter=true` finds no stop, since the found stops are too far apart.
        - `?search_stations=S%2BU%20Alexanderplatz/Memhardstra%C3%9Fe|Alexanderplatz&filter=false` finds Memhardstraße and several Alexanderplatz stops in Germany.
        - `?search_stations=S%2BU%20Alexanderplatz/Memhardstra%C3%9Fe|Alexanderplatz&filter=true` finds Memhardstraße and the Alexanderplatz stop next to it, since stops of one bus system are assumed to be close to each other.
- Search features:
    - Admin area names in the search term are used, up to level 8: `?search_stations=Berlin+Alexanderplatz` only finds the Alexanderplatz in Berlin.
    - Fuzzy search with trigram similarity: `Alekanderplatz` finds stops called Alexanderplatz. Only the closest matches are returned.
    - If no unique station is found, the stations found so far are used to search for one inside
        - a buffered convex hull around them,
        - the admin areas containing them.
- Superusers can import and export the database via `/data_scrapers/stations/import/` and `/export/`. Import only works into empty `BusStation` and `AdminArea` tables.

### Development

#### Tests
The PostgreSQL user needs superuser rights. The selenium tests need [chromedriver](https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions-with-downloads.json) in `PATH`.

#### Styles
The design uses Tailwind. The compiled styles (`tailwind_theme/static/css/dist/styles.css`) are part of the repository. When changing designs, run `python manage.py tailwind start` in parallel to Django to recompile on every change. `python manage.py tailwind build` creates a minified version for production.

#### Translations
Text is marked with `gettext`. Create the translation files for all languages in the settings:
```bash
django-admin makemessages -a
```
Fill in `msgstr` in the `.po` files and compile them with `django-admin compilemessages`.

#### Recreating the database (Linux)
```bash
sudo -i -u postgres
psql -U postgres
```
```sql
DROP DATABASE your_database;
CREATE DATABASE your_database;
\c your_database
CREATE EXTENSION IF NOT EXISTS postgis;
SELECT PostGIS_version();
```

#### Loading a SQL dump
For a text-based dump:
```bash
psql -U YourProjectuser -h 127.0.0.1 YourDBName < DumpFileName.sql
```
`-h 127.0.0.1` connects via TCP, which uses password authentication instead of peer authentication.

#### Scenario types
After a source is uploaded, it is deep-copied and inserted as a `SOURCE_FILE` parent of the `SOURCE` scenario. This happens after zero-duration and zero-distance trips are fixed and opportunity charging stations at depots are created. The `SOURCE_FILE` scenario is never mutated. The `SOURCE` scenario can be changed by the `filter_scenario` view, which permanently removes rotations, stations and lines, as long as the scenario has no other children.

## Support

For questions, contact [ebus2030@rl-institut.de](mailto:ebus2030@rl-institut.de).

## License

This software is licensed under the MIT License, see [LICENSE](LICENSE).

It depends on packages licensed under the GNU Affero General Public License v3.0 (AGPL-3.0), most notably eflips-depot, eflips-eval, eflips-ingest, eflips-impact, eflips-model and [SimBA](https://github.com/rl-institut/SimBA). These keep their own licenses. If you deploy django-simba together with them, e.g. as a web service, the combined work is subject to their AGPL-3.0 obligations, such as offering the corresponding source code to its users.

Some visual assets are licensed from Freepik under a Premium License. They may only be used within this project. They cannot be reused, redistributed or modified outside of it without a valid Freepik license.
