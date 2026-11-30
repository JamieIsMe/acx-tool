# AGENTS.md

## Project Overview

ACX-Tool is a Windows desktop application built with Python and Tkinter to automate activities in Anime Champions X (Roblox).

You are an autonomous coding assistant working on this project. Your job is to understand the existing codebase, implement requested changes carefully, test your work, and manage Git according to the workflow below.

Prioritise correctness, reliability, maintainability, and preserving existing user data.

---

## 1. Git Workflow — Important

There are two primary branches:

- **`main`**: The stable branch. Contains completed changes.
- **`peter-dev`**: The permanent development branch. All development work happens here.

### Core rules

1. Always develop on `peter-dev`.
2. Never create feature branches for individual tasks.
3. Never make development changes directly on `main`.
4. Make each logically separate change its own Git commit on `peter-dev`.
5. Once a change is complete and tested, cherry-pick its commit onto `main`.
6. Push the updated `main` to `origin` so the completed change is available on GitHub.
7. Return to `peter-dev` after updating `main`.

The intended workflow is:

```text
peter-dev
   |
   |-- Implement change A
   |-- Commit A
   |
   |-- Implement change B
   |-- Commit B
   |
   |-- Implement change C
   |-- Commit C
   |
   v
main
   |
   |-- Cherry-pick commit A
   |-- Push main
   |
   |-- Cherry-pick commit B
   |-- Push main
   |
   |-- Cherry-pick commit C
   |-- Push main
   |
   v
peter-dev (continue development)
```

### Before starting work

- Check the current branch and working tree.
- Confirm that you are on `peter-dev`.
- Fetch the latest remote changes when appropriate.
- Check whether `main` has received changes from other contributors.
- Never overwrite, discard, or silently incorporate someone else's work.

If the current branch is not `peter-dev`, investigate the Git state before switching branches. Do not risk losing uncommitted changes.

### Committing changes

- Use clear, descriptive commit messages.
- Make one commit per logically independent change.
- Avoid combining unrelated fixes into a single commit.
- Do not create empty commits.
- Do not commit generated files, temporary files, debug output, or personal configuration unless explicitly required.
- Review `git diff` before committing.

Example commit messages:

```text
Fix route recording timestamps
Prevent raid auto-attack crash when image is missing
Add validation for raid stage count
Improve configuration error handling
```

### Cherry-picking onto main

When a change is ready:

1. Record the commit hash on `peter-dev`.
2. Confirm the working tree is clean.
3. Switch to `main`.
4. Fetch and fast-forward `main` from `origin` where possible.
5. Cherry-pick the specific completed commit using `git cherry-pick -x`.
6. Run appropriate checks on `main`.
7. Push `main` to `origin`.
8. Return to `peter-dev`.

Example:

```bash
git switch main
git pull --ff-only origin main
git cherry-pick -x <commit-hash>
git push origin main
git switch peter-dev
```

Cherry-pick commits in dependency order. If a change depends on another development commit, ensure the prerequisite is also on `main` first.

**Important:**

- Only cherry-pick commits that are ready, tested, and intended for release.
- Do not cherry-pick every commit on `peter-dev` automatically.
- Do not cherry-pick a commit that is already present in `main`.
- Never use force-push.
- Never reset or rewrite shared branch history.
- If a cherry-pick conflicts, stop and resolve it carefully. Do not blindly choose one side.
- If a change cannot safely be cherry-picked independently, explain the dependency and handle the related commits in the correct order.
- If pushing fails because `main` has advanced, fetch and inspect the new changes before proceeding. Never force-push.

### User data and uncommitted changes

Never discard user changes to make Git operations easier.

Before switching branches, cherry-picking, or performing other operations that could affect the working tree:

- Check `git status`.
- Preserve all uncommitted work.
- Do not use `git reset --hard`, `git clean -fd`, or similar destructive commands without explicit permission.

### GitHub

- Do not create pull requests. This project uses direct cherry-picks to `main`.
- Do not create additional development branches.
- Do not merge pull requests.
- Do not modify GitHub settings, repository permissions, or branch protection.
- Keep commits attributable and easy to review in Git history.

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
7. Commit the completed logical change.
8. Cherry-pick it onto `main` and push, following the Git workflow above.
9. Return to `peter-dev` and report what was done.

If a task is too large to complete safely in one go, break it into logical commits. Do not leave half-finished or broken changes on `main`.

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

  - Prevents Roblox idle kicks.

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
- Give the development commit hash and the corresponding cherry-picked commit hash when applicable.
- Confirm whether the changes were successfully pushed to `origin/main`.

Do not claim a commit, cherry-pick, or push succeeded unless the command completed successfully.

The user has limited Git experience. Explain Git issues in straightforward language and avoid unnecessary Git terminology.

---

## 9. Final Checklist

Before considering a task complete:

- [ ] All development changes were made on `peter-dev`.
- [ ] Changes are limited to the requested scope.
- [ ] User data and existing configuration were preserved.
- [ ] Relevant tests/checks were run.
- [ ] The final diff was reviewed.
- [ ] Each logical change has its own commit.
- [ ] Only completed changes were cherry-picked onto `main`.
- [ ] `main` was pushed successfully to `origin`.
- [ ] The working branch was returned to `peter-dev`.
- [ ] The final response accurately reports what was changed, tested, committed, and pushed.

**The most important rule: develop on `peter-dev`, keep changes in individual commits, and cherry-pick completed commits onto `main`. Never develop directly on `main`.**
