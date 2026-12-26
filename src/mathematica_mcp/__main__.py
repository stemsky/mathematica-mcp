import sys

if __name__ == "__main__":
    if len(sys.argv) > 1:
        from .cli import main_cli

        sys.exit(main_cli())
    else:
        from .server import main

        main()
