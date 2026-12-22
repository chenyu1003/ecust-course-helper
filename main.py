"""华东理工大学选课捡漏助手启动入口。"""

from __future__ import annotations

import sys
from pathlib import Path

from app.gui import CourseHelperApp


def main() -> None:
    base_dir = Path(__file__).resolve().parent
    app = CourseHelperApp(base_dir=base_dir)
    app.run()


if __name__ == "__main__":
    sys.exit(main())
