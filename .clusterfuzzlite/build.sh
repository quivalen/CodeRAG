#!/bin/bash -eu
# ClusterFuzzLite / OSS-Fuzz build script. Runs inside base-builder-python, which
# provides Atheris and the `compile_python_fuzzer` helper. Installs CodeRAG so the
# harnesses can import it, then compiles every harness under fuzz/ into $OUT.

pip3 install --no-cache-dir "$SRC/coderag"

for harness in "$SRC/coderag/fuzz/"fuzz_*.py; do
  compile_python_fuzzer "$harness"
done
