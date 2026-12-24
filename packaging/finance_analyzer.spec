# Builds the desktop app as a folder that runs without Python:
#
#     python -m PyInstaller packaging/finance_analyzer.spec
#
# The result is in dist/: "Finance Analyzer" (Windows, Linux) or
# "Finance Analyzer.app" (Mac).
import sys
from pathlib import Path

PROJECT = Path(SPECPATH).parent
sys.path.insert(0, str(PROJECT))
from version import __version__

NAME = "Finance Analyzer"

analysis = Analysis(
    [str(PROJECT / "app.py")],
    pathex=[str(PROJECT)],
    datas=[
        (str(PROJECT / "app_ui"), "app_ui"),
        (str(PROJECT / "rules" / "default_categories.json"), "rules"),
    ],
    hiddenimports=["config_example"],
    # config.py holds the personal paths of whoever builds the app, and
    # charts as image files are only made by the command line tools.
    excludes=["config", "matplotlib", "tkinter", "IPython", "pytest"],
)
archive = PYZ(analysis.pure)
program = EXE(archive, analysis.scripts, exclude_binaries=True, name=NAME, console=False)
folder = COLLECT(program, analysis.binaries, analysis.datas, name=NAME)

if sys.platform == "darwin":
    BUNDLE(
        folder,
        name=f"{NAME}.app",
        bundle_identifier="com.github.srinath-gn.finance-analyzer",
        version=__version__,
        info_plist={
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            # The page in the window is served by the app itself.
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        },
    )
