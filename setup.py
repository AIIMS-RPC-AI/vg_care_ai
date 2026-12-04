#!/usr/bin/env python

"""The setup script."""

from pathlib import Path

from setuptools import find_packages, setup

readme = Path("README.md").read_text()

requirements = [
    "django",
    "djangorestframework",
    "django-environ",
    "pydantic",
    "anthropic",
    "google-genai",
    "pypdf>=5",
]

setup(
    author="Open Healthcare Network",
    author_email="info@ohc.network",
    python_requires=">=3.13",
    classifiers=[
        "Development Status :: 2 - Pre-Alpha",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: MIT License",
        "Natural Language :: English",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.13",
    ],
    description="Draft a CARE questionnaire from a PDF of a blank paper clinical form, using an LLM",
    install_requires=requirements,
    license="MIT license",
    long_description=readme,
    long_description_content_type="text/markdown",
    include_package_data=True,
    keywords="vg_care_ai",
    name="vg_care_ai",
    packages=find_packages(include=["vg_care_ai", "vg_care_ai.*"]),
    url="https://github.com/ohcnetwork/vg_care_ai",
    version="0.1.0",
    zip_safe=False,
)
