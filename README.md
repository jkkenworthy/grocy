-----

<div align="center">
<img alt="Logo" height="50" src="https://raw.githubusercontent.com/grocy/grocy/master/public/img/logo.svg?sanitize=true" />
<h2>ERP Beyond Your Fridge</h2>
<h3>Grocy is a web-based self-hosted groceries & household management solution for your home</h3>
<em><h4>This is a hobby project by <a href="https://berrnd.de">Bernd Bestel</a></h4></em>
</div>

-----

## Give it a try

- Public demo of the latest stable version (`release` branch) &rarr; [https://demo.grocy.info](https://demo.grocy.info)
- Public demo of the current development version (`master` branch) &rarr; [https://demo-prerelease.grocy.info](https://demo-prerelease.grocy.info)

## Features

See the website. &rarr; <https://grocy.info>

## Questions / Help / Bug Reports / Feature Requests

- Help & Usage Questions &rarr;  [r/grocy on Reddit](https://www.reddit.com/r/grocy)
- Bug Reports & Feature Requests &rarr; [Issue Tracker](https://github.com/grocy/grocy/issues/new/choose)

_Please don't send me private messages or call me regarding anything Grocy. I check the issue tracker and the subreddit pretty much daily, but don't provide any support beyond that._

## Community Contributions

See the website for a list of community contributed Add-ons / Tools. &rarr; [https://grocy.info/addons](https://grocy.info/addons)

## How to Install

This version of Grocy is written in Python (FastAPI + SQLite), there is no PHP involved anymore.

- Python 3.11 or newer
- Install the dependencies: `pip install -r requirements.txt`
- Start the server: `python -m grocy --host 0.0.0.0 --port 8080`
  - Use `--data-path /some/dir` (or the environment variable `GROCY_DATA_PATH`) to store the database and uploaded files somewhere else than `data`
- Open `http://<host>:8080`
- &rarr; Default login is user `admin` with password `admin`, please change the password immediately

### Configuration

Settings are read from `data/config.json` and from environment variables prefixed with `GROCY_` (environment variables win), for example:

```json
{
  "currency": "EUR",
  "default_locale": "de",
  "feature_flag_chores": false,
  "default_user_settings": { "stock_due_soon_days": 7 }
}
```

```bash
GROCY_CURRENCY=EUR GROCY_FEATURE_FLAG_CHORES=false python -m grocy
```

See `grocy/config.py` for all available settings and their defaults.

#### Behind a reverse proxy

- `base_path`: serve Grocy under a URL prefix, e.g. `/grocy`
- `base_path_header`: take the URL prefix per request from a header instead, e.g. `X-Ingress-Path` (Home Assistant ingress)
- `reverse_proxy_auth_header`: log in the user named in this header, e.g. `Remote-User`; unknown users are created on first use

Only set the two header settings when the proxy always sets or strips those headers, otherwise any client can send them.

### Running the tests

```bash
pip install -r requirements.txt pytest
python -m pytest
```

### Platform Support

- Python >= 3.11
- SQLite >= 3.40 (the version bundled with Python is normally fine)
  - SQLite 3.54 and later limit the cursors a statement may use to `SQLITE_MAX_EXPR_DEPTH` (1000 by default), which Grocy's triggers on the products table exceed: creating or editing products then fails with "VIEWs and/or subqueries nested too deep". Use a SQLite older than 3.54, or one built with `-DSQLITE_MAX_EXPR_DEPTH=10000`; Grocy logs a warning at startup when the limit is too low
- Recent Firefox, Chrome or Edge

## How to Update

- Pull the latest version while keeping the `data` directory, then restart the server
- Database schema migrations are applied automatically on startup

## Localization

Grocy is fully localizable - the default language is English (integrated into code), a German localization is always maintained by me.

You can easily help translating Grocy on [Transifex](https://explore.transifex.com/grocy/grocy/) if your language is incomplete or not available yet.

The default language can be set via the `default_locale` setting (`data/config.json` or `GROCY_DEFAULT_LOCALE`). _The Python web UI is currently English only; the translation files in `localization` are kept for a future localized UI._

The [pre-release demo](https://demo-prerelease.grocy.info) is available for any translation which is at least 70 % complete and will pull the translations from Transifex 10 minutes past every hour, so you can have a kind of instant preview of your contributed translations. Thank you!

Also any translation which once reached a completion level of 70 % ([`strings` resource](https://app.transifex.com/grocy/grocy/strings/)) will be included in releases.

_RTL languages are not yet supported._

## Motivation

A household needs to be managed. Before Grocy I did this (for almost 10 years) using my first self written software (a C# Windows forms application) and with a bunch of Excel sheets. The software was a pain to use at the end and Excel is Excel. So I searched for and tried different things for a (very) long time, nothing 100 % fitted, so this is my aim for a "complete household management"-thing. ERP your fridge!

## Things worth to know

### REST API

See the integrated Swagger UI instance on [/api](https://demo.grocy.info/api).

The web frontend uses exactly this API for pretty much everything. So everything you can do there is also possible via the API.

### Barcode Readers & Camera Scanning

Some fields (with a barcode icon) also allow to select a value by scanning a barcode. It works best when your barcode reader prefixes every barcode with a letter which is normally not part of a item name (I use a `$`) and sends a `TAB` after a scan.

Additionally it's also possible to use your device camera to scan a barcode by using the camera button on the right side of the corresponding input field (powered by [ZXing](https://github.com/zxing-js/library), totally offline / client-side camera stream processing. Please note due to browser security restrictions, this only works when serving Grocy via a secure connection (`https://`)). [Here](https://www.youtube.com/watch?v=veezFX4X1JU) and [there](https://www.youtube.com/watch?v=Y5YH6IJFnfc) are quick video demos of that.

_My personal recommendation: Use a USB barcode laser scanner. They are cheap and work 1000% better, faster, under any lighting condition and from any angle._

### Barcode Lookup via External Services

Products can be directly added to the database via looking them up against external services by a barcode.

This can be done in-place using the product picker workflow "External barcode lookup" (the workflow dialog is displayed when entering something unknown in any product input field) Quick video demo: <https://www.youtube.com/watch?v=-moXPA-VvGc>

A lookup against [Open Food Facts](https://world.openfoodfacts.org/) is included (`grocy/barcode_lookup.py`) and available via the REST API endpoint `/api/stock/barcodes/external-lookup/{barcode}`.

### Input Shorthands for Date Fields

For (productivity) reasons all date (and time) input (and display) fields use the ISO-8601 format regardless of localization.
The following shorthands are available:
- `MMDD` gets expanded to the given day on the current year, if > today, or to the given day next year, if < today, in proper notation
  - Example: `0517` will be converted to `2026-05-17`
- `YYYYMMDD` gets expanded to the proper ISO-8601 notation
  - Example: `20260417` will be converted to `2026-04-17`
- `YYYYMMe` or `YYYYMM+` gets expanded to the end of the given month in the given year in proper notation
  - Example: `202607e` will be converted to `2026-07-31`
- `[+/-]n[d/m/y]` gets expanded to a date relative to today, while adding (**+**) or subtracting (**-**) the **n**umber of **d**ays/**m**onths/**y**ears, in proper notation
  - Example: `+1m` will be converted to the same day next month
- `x` gets expanded to `2999-12-31` (which is an alias for "never overdue")
- Down/up arrow keys will increase/decrease the date by 1 day
- Right/left arrow keys will increase/decrease the date by 1 week
- Shift + down/up arrow keys will increase/decrease the date by 1 month
- Shift + right/left arrow keys will increase/decrease the date by 1 year

### Keyboard Shorthands for Buttons

Wherever a button contains a bold highlighted letter, this is a shortcut key.
Example: Button "**P** Add as new product" can be "pressed" by using the `P` key on your keyboard.

### Installable Web App (PWA)

Grocy's web frontend is responsive and an "installable web app" ([PWA](https://en.wikipedia.org/wiki/Progressive_web_app), without providing any offline usage capabilities), that provides a pretty native mobile app-like experience without the need for additional tools.

- Quick video demo on Android/Firefox: <https://www.youtube.com/watch?v=L38drVZfwHs>
- Quick video demo on Android/Chrome: <https://www.youtube.com/watch?v=rjLdXUFDNuk>

### Database Migrations

Database schema migrations (the numbered SQL files in `migrations`, plus a few Python migrations in `grocy/migrations.py`) are applied automatically when the server starts. The schema is unchanged, so an existing `grocy.db` from the PHP version can be used as is.

_Please note: Database migrations are supposed to work between releases, not between every commit. If you want to run the current `master` branch (which is the development version), you need to handle that (and more) yourself._

### Disable Features

If you don't use certain feature sets of Grocy (for example if you don't need "Chores"), there are feature flags per major feature set to hide/disable the related UI elements (see the `feature_flag_*` settings in `grocy/config.py`).

### Demo Mode

When the `mode` setting is set to `dev` or `demo` (or `disable_auth` is `true`), authentication is disabled and every request runs as the first user.

## Contributing / Say Thanks

See <https://grocy.info/#say-thanks> if you just want to say thanks or [Contributing](https://github.com/grocy/grocy?tab=contributing-ov-file#contributing-ov-file) for anything else.

## Roadmap

There is none. The progress of a specific bug/enhancement is always tracked in the corresponding request, at least by commit comment references.

[Milestones](https://github.com/grocy/grocy/milestones) are used to indicate in which version the corresponding request was done (`vNEXT` means it's currently planned to do that for the next release).

## Screenshots

### Stock Overview

![Stock overview](https://github.com/grocy/grocy/raw/master/.github/publication_assets/stock.png "Stock overview")

### Shopping List

![Shopping List](https://github.com/grocy/grocy/raw/master/.github/publication_assets/shoppinglist.png "Shopping List")

### Meal Plan

![Meal Plan](https://github.com/grocy/grocy/raw/master/.github/publication_assets/mealplan.png "Meal Plan")

### Chores Overview

![Chores overview](https://github.com/grocy/grocy/raw/master/.github/publication_assets/chores.png "Chores overview")

## License

The MIT License (MIT)
