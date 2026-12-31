# not Bend: CLI entry point. Public input never enters the agent runtime.
import sys


def main() -> int:
    if sys.argv[1:2] == ["grok-public"]:
        from freehand.grok_public import main as public
        return public(sys.argv[2:])
    from freehand.pip_updates import using_installation
    with using_installation():
        from freehand.cli import main as run
        return run()


if __name__ == "__main__":
    sys.exit(main())
