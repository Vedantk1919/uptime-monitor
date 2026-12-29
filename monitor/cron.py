"""Show or install the cron lines that run the checks on time.

  python -m monitor.cron            only show the lines, change nothing
  python -m monitor.cron --install  add them to your crontab, after you say yes
  python -m monitor.cron --remove   take them out again, after you say yes

Your other cron lines are kept.
"""

import argparse
import shlex
import subprocess
import sys

from monitor.config import PROJECT_DIR

BEGIN = "# BEGIN uptime-monitor"
END = "# END uptime-monitor"

# Vitals start at minute 17, away from the uptime checks and from the busy
# start of the hour.
SCHEDULE = (("*/5 * * * *", "uptime"), ("17 */6 * * *", "vitals"))


def our_lines(project=PROJECT_DIR, python=sys.executable) -> list[str]:
    lines = [BEGIN]
    for when, name in SCHEDULE:
        # flock: if the last run is still going, skip this one.
        # cron.log only gets crashes. Normal messages are in uptime.log and vitals.log.
        command = (f"cd {shlex.quote(str(project))} && flock -n data/{name}.lock "
                   f"{shlex.quote(str(python))} -m monitor.{name} 2>> logs/cron.log")
        lines.append(f"{when} {command}".replace("%", r"\%"))  # % is special in cron
    return lines + [END]


def without_our_lines(crontab: str) -> list[str]:
    kept, inside = [], False
    for line in crontab.splitlines():
        if line.strip() == BEGIN:
            inside = True
        elif line.strip() == END and inside:
            inside = False
        elif not inside:
            kept.append(line)
    if inside:
        raise ValueError(f"found '{BEGIN}' without '{END}'. Fix it with: crontab -e")
    return kept


def read_crontab() -> str:
    result = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if result.returncode == 0:
        return result.stdout
    if "no crontab" in result.stderr.lower():
        return ""
    # Stop here: guessing "empty" could wipe someone's cron jobs.
    raise RuntimeError(f"could not read your crontab: {result.stderr.strip()}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Cron setup")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--install", action="store_true", help="add the lines")
    choice.add_argument("--remove", action="store_true", help="take the lines out")
    args = parser.parse_args(argv)

    lines = our_lines()
    if not (args.install or args.remove):
        print("\n".join(lines))
        print("\nNothing was changed. To add these lines: python -m monitor.cron --install",
              file=sys.stderr)
        return 0

    try:
        kept = without_our_lines(read_crontab())
        new = kept + (lines if args.install else [])
        print("Your whole crontab will be:\n")
        print("\n".join(new) or "(empty)")
        if input("\nType yes to save it: ").strip().lower() != "yes":
            print("Nothing was changed.")
            return 1
        for folder in ("data", "logs"):  # the lines above write here
            (PROJECT_DIR / folder).mkdir(exist_ok=True)
        subprocess.run(["crontab", "-"], input="".join(f"{line}\n" for line in new),
                       text=True, check=True)
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"Nothing was changed: {error}", file=sys.stderr)
        return 1
    print("Saved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
