FROM python:3.13-slim

# ffmpeg does the muxing when yt-dlp pulls video and audio as separate streams,
# which HLS sources basically always do
# tesseract reads the title cards of episode verification (verify/ocr.py), English only:
# about 40 MB, in the one image every container shares
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg tesseract-ocr tesseract-ocr-eng ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Every container runs as this user, never root. 10001 is normally no account on the
# host, and deliberately not uid 1000, the first login nearly everywhere and usually one with
# sudo: a process that got out of the container as 1000 would be that login. On the host it
# owns config/ and the staging dir (README's quick start says what to chown). The home directory is where yt-dlp keeps its
# cache, 10's login tokens included. /opt/venv is made here, as root, only because the
# user can't create a directory in /opt.
RUN groupadd --gid 10001 reefarr \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin reefarr \
    && install -d -o 10001 -g 10001 /opt/venv

WORKDIR /app
COPY requirements.txt ./

# The packages go into a virtual environment that user owns, not the system
# site-packages root owns: the loop refreshes yt-dlp with pip once a day (see
# _refresh_ytdlp), and that has to be able to write where yt-dlp is
USER 10001:10001
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt
ENV PATH=/opt/venv/bin:$PATH

# Copied and compiled as root and left that way, so the process can't rewrite the code
# it runs. Compiled here because the user can't write __pycache__ beside it either, and
# every start, and every child the download queue and the web UI start, would compile
# it again
USER root
COPY reefarr/ ./reefarr/
RUN python -m compileall -q reefarr
USER 10001:10001

ENV TVG_CONFIG=/config/config.yml \
    PYTHONUNBUFFERED=1

# only used by the `web` command (see the reefarr-web service in
# docker-compose.yml) — harmless documentation on every other command
EXPOSE 8600

ENTRYPOINT ["python", "-m", "reefarr"]
CMD ["run", "--interval", "3600"]
