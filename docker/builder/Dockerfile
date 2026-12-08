# syntax=docker/dockerfile:1
# Toolchains for building and testing project repositories next to the Ratchet bot. The bot runs
# commands here through `builder` (docker/builder/builder) and builderd.py on 127.0.0.1:8003; both
# containers see the shared volume at /opt/data under the same paths.
FROM eclipse-temurin:25-jdk-noble

SHELL ["/bin/bash", "-eo", "pipefail", "-c"]

RUN apt-get -o Acquire::Retries=3 update; \
    apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
        ca-certificates curl git git-lfs jq make g++ python3 unzip xz-utils zsh procps; \
    rm -rf /var/lib/apt/lists/*

# name|url|sha256|comma-separated archive members to install into /usr/local/bin
ARG TOOLS="\
gitleaks|https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz|551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb|gitleaks \
kustomize|https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv5.8.3/kustomize_v5.8.3_linux_amd64.tar.gz|cb9e31198d3f63b44848bd0afc4c8efc56e6cfef9c93a4a39a211940e6decd61|kustomize \
kubeconform|https://github.com/yannh/kubeconform/releases/download/v0.8.0/kubeconform-linux-amd64.tar.gz|9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883|kubeconform \
actionlint|https://github.com/rhysd/actionlint/releases/download/v1.7.12/actionlint_1.7.12_linux_amd64.tar.gz|8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8|actionlint \
shellcheck|https://github.com/koalaman/shellcheck/releases/download/v0.11.0/shellcheck-v0.11.0.linux.x86_64.tar.xz|8c3be12b05d5c177a04c29e3c78ce89ac86f1595681cab149b65b97c4e227198|shellcheck-v0.11.0/shellcheck \
uv|https://github.com/astral-sh/uv/releases/download/0.13.10/uv-x86_64-unknown-linux-gnu.tar.gz|bf65ac1a0af10f92c522d91ac096c7c0a39657647b155577e7836c2cbbb4526c|uv-x86_64-unknown-linux-gnu/uv,uv-x86_64-unknown-linux-gnu/uvx \
docker|https://download.docker.com/linux/static/stable/x86_64/docker-29.10.1.tgz|061642059fa7f2ed9b2f04a327a951cff4249585cf04b2661c2a6539197c9962|docker/docker"
RUN tmp=$(mktemp -d); \
    for tool in $TOOLS; do \
        IFS='|' read -r name url sum members <<<"$tool"; \
        curl -fsSL --retry 3 -o "$tmp/$name.archive" "$url"; \
        echo "$sum  $tmp/$name.archive" | sha256sum -c -; \
        mkdir "$tmp/$name"; tar -xf "$tmp/$name.archive" -C "$tmp/$name"; \
        for member in ${members//,/ }; do install -m 0755 "$tmp/$name/$member" /usr/local/bin/; done; \
    done; \
    rm -rf "$tmp"

ARG COMPOSE_VERSION=v5.8.1
ARG COMPOSE_SHA256=cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359
RUN mkdir -p /usr/local/lib/docker/cli-plugins; \
    curl -fsSL --retry 3 -o /usr/local/lib/docker/cli-plugins/docker-compose \
        "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-x86_64"; \
    echo "${COMPOSE_SHA256}  /usr/local/lib/docker/cli-plugins/docker-compose" | sha256sum -c -; \
    chmod 0755 /usr/local/lib/docker/cli-plugins/docker-compose

ARG MAVEN_VERSION=3.9.16
ARG MAVEN_SHA512=831a8591fe20c8243b1dbe7d71e3244f31d1665b0804b2e825e38cbbe5ce0cafb8338851f90780735568773e0a6cd07bbec107cda0b896b008b861075358b6f6
RUN curl -fsSL --retry 3 -o /tmp/maven.tgz \
        "https://archive.apache.org/dist/maven/maven-3/${MAVEN_VERSION}/binaries/apache-maven-${MAVEN_VERSION}-bin.tar.gz"; \
    echo "${MAVEN_SHA512}  /tmp/maven.tgz" | sha512sum -c -; \
    mkdir /opt/maven; tar -xzf /tmp/maven.tgz -C /opt/maven --strip-components=1; rm /tmp/maven.tgz; \
    ln -s /opt/maven/bin/mvn /usr/local/bin/mvn

# Node per repository: 24 by default, 21 and 22 for repositories whose CI pins them
# (`fnm exec --using=22 -- pnpm test`). pnpm and yarn come from corepack per packageManager.
ARG FNM_VERSION=v1.39.0
ARG FNM_SHA256=7807664f39d39fc518da1c35ba0181e4b3267603c4b1dedeb4b5fc6ae440a224
ARG NODE_VERSIONS="21.7.3 22.23.5 24.22.3"
ENV FNM_DIR=/opt/fnm
RUN curl -fsSL --retry 3 -o /tmp/fnm.zip "https://github.com/Schniz/fnm/releases/download/${FNM_VERSION}/fnm-linux.zip"; \
    echo "${FNM_SHA256}  /tmp/fnm.zip" | sha256sum -c -; \
    unzip -q /tmp/fnm.zip -d /usr/local/bin; chmod 0755 /usr/local/bin/fnm; rm /tmp/fnm.zip; \
    for v in $NODE_VERSIONS; do fnm install "$v"; done; \
    fnm default 24.22.3; \
    PATH=/opt/fnm/aliases/default/bin:$PATH corepack enable --install-directory /usr/local/bin; \
    chmod -R a+rX /opt/fnm

ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python
RUN uv python install 3.12 3.13; chmod -R a+rX /opt/uv-python

COPY builderd.py /opt/builder/builderd.py

ENV PATH=/opt/fnm/aliases/default/bin:/usr/local/bin:/opt/java/openjdk/bin:/usr/bin:/bin \
    HOME=/opt/data \
    MAVEN_HOME=/opt/maven \
    COREPACK_HOME=/opt/data/.cache/corepack \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0 \
    UV_PYTHON_DOWNLOADS=never \
    CI=true

USER 10000:10000
WORKDIR /opt/data
CMD ["python3", "-I", "/opt/builder/builderd.py"]
