# The stub inference engine: one image that answers to every engine's argv.
# See derate_stub.py for what it does and what it never does (infer).
#
#   docker build -t derate-local/stub-engine:latest tests/Drate_infrince_data/stub_engine
#
# The launcher runs the engine as the container's entrypoint (PID 1), as the
# uid that owns the HF cache, with HOME=/tmp -- so every name below is a
# world-readable file, and each shim `exec`s so the stub keeps PID 1.
FROM python:3.12-slim

COPY derate_stub.py /opt/derate-stub/derate_stub.py

RUN set -eu; \
    site=$(python3 -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])'); \
    cp /opt/derate-stub/derate_stub.py "$site/derate_stub.py"; \
    for engine in vllm llama-server; do \
      name=$engine; [ "$engine" = llama-server ] && name=llamacpp; \
      printf '#!/bin/sh\nexec python3 -m derate_stub %s "$@"\n' "$name" > "/usr/local/bin/$engine"; \
      chmod 0755 "/usr/local/bin/$engine"; \
    done; \
    mkdir -p "$site/sglang" "$site/control_plane/runtimes"; \
    touch "$site/sglang/__init__.py" "$site/control_plane/__init__.py" "$site/control_plane/runtimes/__init__.py"; \
    printf 'import sys\nfrom derate_stub import main\nsys.exit(main("sglang", sys.argv[1:]))\n' > "$site/sglang/launch_server.py"; \
    printf 'import sys\nfrom derate_stub import main\nsys.exit(main("tts", sys.argv[1:]))\n' > "$site/control_plane/runtimes/tts.py"; \
    chmod -R a+rX "$site" /opt/derate-stub

LABEL io.derate.stub-engine="1"
ENTRYPOINT ["vllm"]
