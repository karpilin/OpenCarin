# Tools to build and run the unit emulator; the repository is mounted, nothing of it is copied into the image.
#   docker build -t opencarin-unit tools/unit_emulator
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev make && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir pytest
WORKDIR /repo
