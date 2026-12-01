# AGENTS.md

## Project Overview

ACX-Tool is a Windows desktop application built with Python and Tkinter to automate activities in Anime Champions X (Roblox).

You are an autonomous coding assistant working on this project. Your job is to understand the existing codebase, implement requested changes carefully, test your work, and manage Git according to the workflow below.

Prioritise correctness, reliability, maintainability, and preserving existing user data.

---

## Multi-profile and Display Compatibility

ACX-Tool supports multiple user profiles and a variety of computer setups, including different screen sizes, UI layouts, and UI scaling. Keep these differences in mind when designing or changing features: do not assume one profile, resolution, layout, or scale, and prefer adaptive measurements and profile-aware paths.

---

## 1. Git Workflow — Important

- Do development work on `peter-dev`; do not create per-task branches.
- Never switch to `main`, ask the user to switch to `main`, or push to `main`.
- Do not commit or push unless the user explicitly asks.
- Do not create pull requests, merge pull requests, or modify GitHub settings.
- Before editing, inspect the current branch and working tree. If not on `peter-dev`, stop and explain the situation rather than switching branches.
- Preserve existing user changes. Never use destructive Git commands such as `git reset --hard` or `git clean -fd`.
- Review the relevant diff and tests before reporting completion. Keep unrelated changes out of the task.

---

## 2. Development Approach

Work autonomously, but do not make unnecessary changes.

For each task:

1. Understand the requested behaviour.
2. Inspect the relevant files and how they interact with the rest of the application.
3. Identify the smallest sensible implementation.
4. Make the change on `peter-dev`.
5. Test the change and check for regressions.
6. Review the final diff.
7. Report the result and validation concisely. Only commit or push if the user explicitly requests it.

If a task is too large to complete safely in one go, break it into logical steps and leave the working branch in a usable state.

### Scope control

- Do not refactor unrelated code while fixing a specific issue.
- Avoid unnecessary dependencies.
- Avoid introducing abstractions that make simple code harder to understand.
- Follow existing project conventions unless there is a good reason to improve them.
- Prefer small, understandable changes over large rewrites.
- Do not change application behaviour that was not part of the request unless required to fix a related bug.

### When uncertain

- Investigate before making assumptions.
- If multiple approaches are reasonable, prefer the simplest one consistent with the existing architecture.
- Ask the user when a decision could materially change the application's behaviour, data format, or architecture.
- Do not silently remove existing functionality.

---

## 3. Project Architecture

### Important files

- `main.py`

  - Application entry point and Tkinter GUI.
  - Manages mode selection, configuration, worker threads, UI events, logging, and the stop hotkey.

- `core.py`

  - Shared automation functionality.
  - Contains `Context`, `HUD`, and `Homing`.
  - Handles input simulation, screenshots, image recognition, timing, logging, and shared configuration.

- `overlay.py`

  - Implements the transparent click-through overlay used for mouse alignment.

- `modes/__init__.py`

  - Mode registry and dynamic mode loading.
  - Built-in modes are explicitly imported for PyInstaller compatibility.

- `modes/afk.py`

  - Implements the configurable Auto-clicker.

- `modes/mob_farm.py`

  - Records and replays keyboard and mouse input sequences.

- `modes/record_route.py`

  - Records raid movement routes and stage/fight markers.
  - Uses `Homing` to calibrate and return to a starting position.

- `modes/raid.py`

  - Automates raid runs using image recognition and recorded routes.
  - Contains the raid state machine, route playback, auto-attack handling, and recovery logic.

### Data directories

- `images/`: Image templates used for screen recognition.
- `images/cards/`: Raid card templates.
- `routes/`: Recorded raid routes and home calibration data.
- `farms/`: Recorded Mob Farm sequences.

Treat these directories as important user data.

---

## 4. Preserving User Data

This is especially important.

The following files and directories may contain user-created data:

- `config.json`
- `routes/`
- `farms/`
- `images/`

Rules:

- Never delete or overwrite user-created routes, farms, or image templates without explicit permission.
- Do not replace existing configuration files with defaults.
- When changing a configuration format, preserve existing values and provide sensible backwards compatibility.
- Do not regenerate calibration data unless explicitly requested.
- Do not remove files merely because they appear unused.
- Do not include personal recordings or local configuration in commits unless they are intentionally part of the change.
- Put new default settings in `shared/config.json` only. Profile config files should contain only intentional values that differ from Shared; do not copy shared defaults into profiles.

If a change requires modifying a data format, explain the migration and preserve compatibility where practical.

---

## 5. Testing and Reliability

There is currently no established comprehensive test suite.

Use the most appropriate checks available for each change.

Examples:

- Run Python syntax/compilation checks.
- Test pure functions independently where practical.
- Use mocks for screen recognition, keyboard input, mouse input, and timing when testing automation logic.
- Test configuration loading and malformed configuration handling.
- Check that existing route and farm JSON files remain valid.
- Verify that imports and mode registration still work.
- Check that the application can still be packaged using the existing build process when relevant.

Do not perform real Roblox input automation as part of automated tests.

### Important implementation considerations

- `core.py` contains Windows-specific functionality and screen/input initialisation.
- Some functionality relies on `pyautogui`, `pydirectinput`, OpenCV, and `pynput`.
- `core.py` currently takes a screenshot during module initialisation, which can complicate headless testing.
- Avoid large architectural changes solely to make tests easier. Prefer focused tests and mocks unless a genuine design improvement is justified.

Never claim that something has been tested if it has not.

---

## 6. Code Quality

- Use descriptive names.
- Keep functions focused.
- Avoid unnecessary duplication.
- Handle expected errors gracefully.
- Avoid swallowing exceptions silently.
- Provide useful logging for failures in automation flows.
- Ensure background worker threads can stop cleanly.
- Release held keyboard and mouse inputs when stopping or exiting an automation.
- Avoid blocking the Tkinter main thread.
- Keep UI updates thread-safe.
- Avoid unnecessary screenshot processing or repeated disk writes in frequently executed loops.
- Preserve compatibility with the project's existing Python and dependency setup.

---

## 7. Dependencies and Packaging

The project currently uses:

- `pyautogui`
- `pydirectinput`
- `opencv-python`
- `pillow`
- `pynput`
- `numpy`

Before adding a dependency:

1. Check whether the functionality can be implemented with existing dependencies.
2. Consider the impact on Windows installation and packaging.
3. Update `requirements.txt` if a new dependency is genuinely needed.
4. Ensure the PyInstaller build process remains compatible.

Relevant build files:

- `build.bat`
- `.github/workflows/release.yml`

Keep these files consistent when changing packaging behaviour.

---

## 8. Communication

Keep the user informed without overwhelming them.

When working on a task:

- Briefly explain what you intend to change.
- Mention important risks or assumptions before making potentially disruptive changes.
- Provide concise progress updates for longer tasks.
- Report which files were changed.
- Explain what was tested and whether it passed.
- Mention commits or pushes only when the user explicitly requested them.
- Keep the final response concise and focused on the outcome and relevant validation.
- Do not routinely repeat that changes are uncommitted or that nothing was pushed; mention Git status only when it affects the task or the user asks.

The user has limited Git experience. Explain Git issues in straightforward language and avoid unnecessary Git terminology.

---

## 9. Final Checklist

Before considering a task complete:

- [ ] All development changes were made on `peter-dev`.
- [ ] Changes are limited to the requested scope.
- [ ] User data and existing configuration were preserved.
- [ ] Relevant tests/checks were run.
- [ ] The final diff was reviewed.
- [ ] No commit, branch switch, or push was made unless explicitly requested.
- [ ] The final response accurately reports what was changed and tested.

**The most important rule: develop on `peter-dev`; never switch to or push to `main`. Do not commit or push unless the user explicitly asks.**
