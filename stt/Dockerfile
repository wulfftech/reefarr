FROM python:3.12-slim

# The speech-to-text service for episode verification: Whisper small on the GPU. See
# docs/verification.md. 3.12 because PyAV 14 (below) has a wheel for it.

RUN groupadd --gid 10001 stt \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin stt

WORKDIR /app
COPY requirements.txt ./
# - av below 15: faster-whisper reads audio through PyAV, and 15 removed an option it uses
# - the CUDA libraries come from pip's nvidia-* wheels, and ctranslate2 finds them only on
#   LD_LIBRARY_PATH, set before Python starts (ENV below). They are namespace packages, so the
#   folders are where pip put them, checked here against what Python says
RUN pip install --no-cache-dir -r requirements.txt
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib
RUN python -c "import os, nvidia.cublas.lib as b, nvidia.cudnn.lib as d; \
    want = [list(b.__path__)[0], list(d.__path__)[0]]; \
    assert want == os.environ['LD_LIBRARY_PATH'].split(':'), want"

# the model in the image, so the service never reaches the internet once built
RUN python -c "from faster_whisper.utils import download_model; \
    download_model('small', output_dir='/models/small')" \
    && chmod -R a+rX /models

COPY server.py ./
RUN python -m compileall -q server.py

USER 10001:10001
ENV PYTHONUNBUFFERED=1
EXPOSE 8610
HEALTHCHECK --interval=1m --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8610/health', timeout=5)"
CMD ["python", "server.py"]
