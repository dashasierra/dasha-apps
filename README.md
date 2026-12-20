# Dasha applications

The catalogue of applications for [Dasha Desktop](https://github.com/dashasierra/dasha-framework). Dasha Desktop reads <https://dashasierra.github.io/dasha-apps/index.json>, which this repository builds, to offer them in **Settings → Applications → Browse...**, and to `dasha search-apps`, `dasha get-app` and `dasha update-apps`.

There is no server. An application is one file in `apps/`, an index is built from them when a change is merged, and GitHub Pages serves it.

## What is in it

- **Notepad** and **Terminal**, the example applications of Dasha Framework's `apps/` folder, so that a computer with only the package from PyPI can have them (`dasha get-app notepad`). Their entries point at the commit of the 0.0.2 release, and so they need `min_dasha = "0.0.2"`. Installing one unpacks that release's whole `apps/` folder (16 files, including the other examples and their tests), because an entry can name a folder but not a single file in it; only the script that the entry names is run.

## Adding an application

1. Copy `examples/notepad.toml` to `apps/ID.toml`, where `ID` is the application's id (lower-case letters, digits and hyphens), and change it. The format is in [the catalogue's documentation](https://dasha-framework.readthedocs.io/en/latest/catalogue.html).
2. Pin it to what you want installed:
   - GitHub: `repo` and the full 40-character `commit` (not a branch or a tag).
   - A single script: its `url` and the `sha256` (`python -c "import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" tool.py`).
   - PyPI: the `package`, and the `version` of the entry.
3. Check it:

   ```
   python -m pip install -r requirements-build.txt
   python build_index.py --online
   ```

   With `--online` it also fetches what the entry points at, unpacks it as the desktop would, and looks for the script or module. Without it, only the format is checked.
4. Open a pull request. The check runs on it, and the owner reviews what is pinned (the template has the list).

To **update** an application, change `version` and the pin (the new `commit`, `sha256` or release) in the same pull request. Desktops that have it offer the update.

To **remove** one, delete its file. What was installed stays on the computers it was installed on, and `dasha update-apps` just stops finding it.

## What is checked, and what is not

The format is checked by Dasha Framework's own code, so an entry that passes is one the desktop reads, and an unknown setting (usually a typing mistake) is refused. With `--online`, that the pin can be fetched, that a zip is safe to unpack, that a PyPI release exists, is not yanked, and (like each pinned requirement) allows the entry's `min_python` by its own `requires_python` (an entry with no `min_python` is taken to need Python 3.12, which Dasha Framework needs), that a file's hash matches, and that a script is Python. **Whether the code is good is not checked by a program**: that is the review.

`check.yml` runs the online check on every pull request and once a week, so an entry whose repository was deleted, or whose release was yanked, shows up as a failing check.

## Keeping pins up to date

`update-pins.yml` runs daily and opens a pull request when an application has a newer release: for a PyPI entry, the newest stable release that is not yanked; for a GitHub entry, the newest release of the repository, pinned to the commit its tag names. A `file` entry has no upstream to ask, so it is updated by hand. Each pull request changes only the `version` and the pin, and says so; before it is opened, the new entry is checked online as `--online` does it.

**A pull request from the bot has not been read by anyone.** It is a convenience for finding the new pin, and the review is the same as for any other change (the pull request has the checklist). A release that is not newer, has no stable version, or whose number cannot be compared is reported in the run's summary, not guessed at. So is a release whose tag now names a different commit than the one pinned, which is worth a look.

You can run it yourself, and nothing is written unless you say so:

```
python update_pins.py            # what is newer
python update_pins.py --write    # edit the entries
```

Two things to set up (the workflow's comment says how): allow Actions to create pull requests, and, so that `check.yml` runs on the bot's pull requests, a `BOT_TOKEN` secret (GitHub does not start workflows for a pull request that its own token opens). It is not followed: `requirements` are not moved, only what an entry installs.

## Publishing

`publish.yml` builds `site/index.json` when something is merged into `master`, and publishes it with GitHub Pages. Set it up once: **Settings → Pages → Source: GitHub Actions**. The address is then `https://OWNER.github.io/dasha-apps/index.json`, which must be the `DEFAULT_URL` in Dasha Framework's `dasha/catalogue.py`.

Other people can run a catalogue of their own the same way (copy this repository), and add it with `dasha add-catalogue NAME URL`.

## Layout

| | |
|---|---|
| `apps/` | One `ID.toml` for each application. What is published. |
| `examples/` | An example entry. Not published. |
| `build_index.py` | Checks the entries and writes `site/` (`index.json` and a page that lists them). |
| `update_pins.py` | Finds newer releases, and edits the version and pin. |
| `propose.py` | Opens a pull request for each (run by `update-pins.yml`). |
| `tests/` | Tests of `build_index.py`, which fetch nothing: `python -m unittest discover -s tests -t .` |
| `requirements-build.txt` | The version of Dasha Framework that does the checking and publishing. It is the framework's `master` until the first release that has the catalogue code, then a pinned release. |
| `.github/workflows/canary.yml` | Runs the tests and the build with the framework's latest `master` every day, so a change there that this catalogue cannot read is found before it is released. Not a required check. |
