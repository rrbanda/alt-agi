"""``python -m alt_agi <command>``: the CLI without the console script (the image installs the
package's dependencies only, so ``alt-agi`` is not on PATH there)."""

from alt_agi.cli import cli

if __name__ == "__main__":
    cli()
