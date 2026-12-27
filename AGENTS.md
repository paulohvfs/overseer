# Working on Overseer

- Python 3.10 and later, with nothing but the standard library. The panel is plain HTML, CSS and JavaScript, without a build step.
- Everything is in English: the panel, the terminal, the docs, the code and the commits.
- It is for any project and any system. No name, path or habit of one project or computer goes into the code or the texts.
- Before you change `src/overseer/panel_web`, read [the design of the panel](docs/design.md). It says where a new thing goes, and what goes out for it.
- What the user notices goes into `CHANGELOG.md` under "Unreleased", and into the page of `docs/` that is about it.
- The tests use fake agents only. The whole suite takes long, so run the modules of what you changed first:

  ```bash
  PYTHONPATH=src python3 -m unittest tests.test_look tests.test_panel
  ```
