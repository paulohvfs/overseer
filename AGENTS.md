# Working on Overseer

- Python 3.10 and later, with nothing but the standard library. The panel is plain HTML, CSS and JavaScript, without a build step.
- Everything is in English: the panel, the terminal, the docs, the code and the commits.
- It is for any project and any system. No name, path or habit of one project or computer goes into the code or the texts.
- Before you change `src/overseer/panel_web`, read [the design of the panel](docs/design.md). It says where a new thing goes, and what goes out for it.
- What the user notices goes into `CHANGELOG.md` under "Unreleased", and into the page of `docs/` that is about it.
- The tests use fake agents only. The whole suite takes long, so run what is about your change first, by a part of its name. Without a name it runs all of them, on a copy, so you can go on meanwhile:

  ```bash
  python3 tools/test.py test_look test_panel
  python3 tools/test.py
  ```

- After a change in the panel, `python3 tools/look.py` opens every page and window in a real browser, as on a phone and on a computer, and finds what is covered, cut off or does nothing. `--pictures FOLDER` keeps pictures of them.
- `python3 tools/preview.py FOLDER` puts what is here into the folder that a panel runs from, as the next preview. It does so only when `look.py` finds nothing.
