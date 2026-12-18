import sys
try:
    from .app import main
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        sys.exit('Qt editor requires PySide6. Install it with: python -m pip install -r requirements-qt.txt')
    raise
raise SystemExit(main())
