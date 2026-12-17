# derate/ds4 -- DwarfStar 4 (github.com/antirez/ds4) for a DGX Spark.
#
# ds4 publishes no image and no releases, so this builds one commit of it.
# It loads only its own GGUF files: which ones derate has proved on this build
# is engines/ds4/models.json, and moving DS4_REF means proving them again
# (skill derate-add-engine, "Moving ds4 to a newer commit").
#
# Build it on the Spark that will run it: the host code is compiled for the
# CPU doing the build, and the GPU code for GB10 (sm_121a) only.
#
#     docker build -f docker/ds4.Dockerfile -t ghcr.io/pizzaman213/derate/ds4:latest docker
#
# Not published: the tag is local to the node that built it, like tts.
FROM nvcr.io/nvidia/cuda:13.2.0-devel-ubuntu24.04@sha256:f9492f2eea77fbc3d0c14fa8738f35946b42da72917bf5959d284ca39b4f209a AS build
ARG DS4_REF=812770d85a35bcaa402cfd99bc2f35589131f011
RUN apt-get update && apt-get install -y --no-install-recommends git make ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git init -q && git fetch -q --depth 1 https://github.com/antirez/ds4 ${DS4_REF} \
 && git checkout -q FETCH_HEAD

# ds4-server has no login and no health route, and derate runs engines on the
# host network. The patch asks for DS4_API_KEY as a bearer token on everything
# but GET /health, which it adds, and keeps nothing a caller without the key
# sends. It also adds --version (the commit: ds4 has no releases), which the pin
# check reads, and --served-model-name, because derate asks a port which model
# it serves before calling it ready. `git apply` fails the build when upstream
# moves that code: re-make the patch, do not drop it.
COPY ds4-server.patch /tmp/ds4-server.patch
RUN git apply /tmp/ds4-server.patch && sed -i "s/@DS4_REF@/${DS4_REF}/" ds4_server.c \
 && make -B ds4-server CUDA_ARCH=sm_121

FROM nvcr.io/nvidia/cuda:13.2.0-base-ubuntu24.04@sha256:36cccda4bebc3b0b1ebe1907ead8169cf144d45df890be871b36b304cf91145a
COPY --from=build /usr/local/cuda/lib64/libcublas.so.* /usr/local/cuda/lib64/libcublasLt.so.* /usr/local/cuda/lib64/
COPY --from=build /src/ds4-server /usr/local/bin/ds4-server
# The commit's own list of models, which `python3 -m tests.ds4_models --check`
# compares with engines/ds4/models.json.
COPY --from=build /src/download_model.sh /src/LICENSE /usr/local/share/ds4/
RUN ldconfig /usr/local/cuda/lib64 && ! ldd /usr/local/bin/ds4-server | grep "not found" \
 && ds4-server --version
CMD ["ds4-server", "--help"]
