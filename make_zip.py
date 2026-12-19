from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


PROJECT_FOLDER = Path(__file__).parent
ZIP_NAME = PROJECT_FOLDER / "ind_option_scanner.zip"

EXCLUDE = {
    "ind_option_scanner.zip",
    "__pycache__",
    ".streamlit",
}


with ZipFile(
    ZIP_NAME,
    "w",
    compression=ZIP_DEFLATED,
) as archive:
    for path in PROJECT_FOLDER.rglob("*"):
        if path.is_dir():
            continue

        if any(
            excluded in path.parts
            for excluded in EXCLUDE
        ):
            continue

        archive.write(
            path,
            path.relative_to(PROJECT_FOLDER),
        )

print(
    f"ZIP ready: {ZIP_NAME}"
)
