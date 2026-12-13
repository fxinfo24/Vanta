# Archive

Retired code, kept for history only. Nothing in the live app imports
anything in this folder, and no deploy builds it.

## `enterprise/` (former `app/enterprise/`)

`team_management.py`, `monetization.py`, `whitelabel.py`. No Flask route
ever referenced these modules. They also point at tables that do not
exist (`analyses`, `teams`, `subscription_plans`, ...), so they cannot
run as-is. Moved here on 2026-12-14 via `git mv`, so history is kept.

## `mobile/` (former `mobile/`)

An Expo skeleton: two layout files, `app.json`, `package.json`, and
empty `components/`, `services/`, `types/`, `utils/` folders. No CI job,
build, or deploy ever used it. Moved here on 2026-12-14 via `git mv`.

A real mobile app now lives at `mobile/` (restored 2026-12-14 with real
screens calling the live API). This archived copy is history only.

## Not archived: `app/desktop/`

The PyQt desktop app stays in place. `bin/run.py` and `app/__init__.py`
import `app.desktop.app.main`, so archiving it would break a live entry
point. It is not part of the web deploy, but it is real, runnable code.
