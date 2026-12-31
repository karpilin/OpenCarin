# Tools to build and run the unit emulator. The repository is mounted; only requirements.txt is copied into the image.
#   docker build -t opencarin-unit tools/unit_emulator
# The build installs the package mk4emu from GitHub at the commit in requirements.txt. That needs network access to github.com, and
# read access to that repository without a password: the build passes no credentials. Build again when requirements.txt changes.
# uv is for the "uv run --with-requirements ..." commands of the evidence claims; it downloads what they need at their first run.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends gcc git libc6-dev make && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir pytest uv
COPY requirements.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements.txt
# not .venv in the mounted repository, which can be that of the host
ENV UV_PROJECT_ENVIRONMENT=/opt/opencarin-venv
WORKDIR /repo
