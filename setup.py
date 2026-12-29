"""
@author axiner
@version v0.1.0
@created 2026/12/26 12:26
@abstract
@description
@history
"""

import re
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from shutil import rmtree

from setuptools import Command, find_packages, setup

here = Path(__file__).resolve().parent
pkg_name = "aimocker"


def read_version() -> str:
    """从包内 __init__.py 读取版本，避免导入依赖。"""
    init_file = here / pkg_name / "__init__.py"
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', init_file.read_text(encoding="utf-8"), re.M)
    if not match:
        raise RuntimeError(f"Cannot find __version__ in {init_file}")
    return match.group(1)


def read_long_description() -> str:
    readme = here / "README.md"
    return readme.read_text(encoding="utf-8") if readme.is_file() else ""


class BuildCommand(Command):
    description = "Build the package(.whl)"
    user_options = []

    def initialize_options(self):
        pass

    def finalize_options(self):
        pass

    def run(self):
        self._clean_dist_dirs()
        self._update_version()
        subprocess.run([sys.executable, "-m", "build", "--wheel", "--no-isolation"], check=True)

    @staticmethod
    def _clean_dist_dirs():
        for path in ("dist", "build", f"{pkg_name}.egg-info"):
            with suppress(FileNotFoundError):
                rmtree(here / path)

    def _update_version(self):
        """若存在 .history，则以其首个版本号为准同步到 __init__.py。"""
        history = here / ".history"
        if not history.is_file():
            return
        version = None
        for line in history.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                version = line[3:].strip().removeprefix("v")
                break
        if not version:
            raise ValueError("Please set version in .history")
        init_file = here / pkg_name / "__init__.py"
        content = init_file.read_text(encoding="utf-8")
        content = re.sub(r'(__version__\s*=\s*")[^"]*(")', rf"\g<1>{version}\g<2>", content)
        init_file.write_text(content, encoding="utf-8", newline="\n")
        self.distribution.metadata.version = version


class PublishCommand(Command):
    description = "Publish the package(.whl)"
    user_options = []

    def initialize_options(self):
        pass

    def finalize_options(self):
        pass

    def run(self):
        self.run_command("bld")
        artifacts = sorted(str(p) for p in (here / "dist").glob("*"))
        subprocess.run([sys.executable, "-m", "twine", "upload", "--verbose", *artifacts], check=True)


setup(
    name="aimocker",
    version=read_version(),
    description="Mock OpenAI / Anthropic text, image, audio and video APIs for development, testing and demos without consuming tokens or incurring model costs, with reproducible errors and delays.",
    long_description=read_long_description(),
    long_description_content_type="text/markdown",
    author="axiner",
    author_email="atpuxiner@163.com",
    url="https://github.com/atpuxiner/aimocker",
    project_urls={
        "Homepage": "https://github.com/atpuxiner/aimocker",
        "Source": "https://github.com/atpuxiner/aimocker",
        "Issues": "https://github.com/atpuxiner/aimocker/issues",
    },
    license="MIT",
    license_files=["LICENSE"],
    packages=find_packages(include=[pkg_name, f"{pkg_name}.*"]),
    python_requires=">=3.12",
    install_requires=[
        "click>=8.4",
        "fastapi>=0.165",
        "uvicorn>=0.55",
        "pydantic-settings>=2.16",
        "platformdirs>=4.9",
        "uuid-utils>=1.3",
        "pillow>=12.2",
        "numpy>=2.5",
        "imageio-ffmpeg>=0.8",
        "toollib>=2.2",
    ],
    entry_points={
        "console_scripts": ["aimocker=aimocker.cli:main"],
    },
    keywords=[
        "aimocker",
        "aimock",
        "openai",
        "anthropic",
        "claude",
        "llm",
        "mock-api",
        "api-mock",
        "mock-server",
        "testing",
    ],
    classifiers=[
        "Development Status :: 4 - Beta",
        "Framework :: FastAPI",
        "Intended Audience :: Developers",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Topic :: Internet :: WWW/HTTP :: HTTP Servers",
        "Topic :: Software Development :: Testing",
    ],
    cmdclass={
        "bld": BuildCommand,
        "pub": PublishCommand,
    },
    options={
        "bdist": {"plat_name": "any"},
    },
)
