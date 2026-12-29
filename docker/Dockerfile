# leanspec 검사를 Lean을 컴퓨터에 설치하지 않고 실행하기 위한 이미지.
# Lean 도구는 처음 실행할 때 내려받는다. 아래처럼 호스트 폴더를 연결해 두면 한 번만 받는다.
#   docker build -t leanspec docker
#   docker run --rm -e ELAN_HOME=/elan -v "$HOME/.cache/leanspec-elan":/elan -v "$PWD":/work leanspec
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git python3 \
    && rm -rf /var/lib/apt/lists/*
ENV ELAN_HOME=/opt/elan PATH=/opt/elan/bin:$PATH
RUN curl -sSf https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh \
    | sh -s -- -y --no-modify-path --default-toolchain leanprover/lean4:stable
WORKDIR /work
CMD ["python3", ".leanspec/gate.py", "check", "--strict"]
