# Build image for CodeRAG's Atheris fuzz harnesses, driven by ClusterFuzzLite
# (and compatible with OSS-Fuzz). base-builder-python ships Atheris plus the
# `compile_python_fuzzer` helper that build.sh uses to bundle each harness.
FROM gcr.io/oss-fuzz-base/base-builder-python

COPY . $SRC/coderag
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/coderag
