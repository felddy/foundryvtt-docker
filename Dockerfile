# syntax=docker/dockerfile:1

ARG CONTAINER_VERSION
ARG FOUNDRY_RELEASE_URL
ARG FOUNDRY_VERSION
# Base image coordinates.  DEBIAN_SUITE is the single source of truth: it
# selects the node image variant below and the Debian archives tracked by the
# archive-state stage.  NODE_VERSION is pinned exactly because no scanner can
# flag the upstream node binary against Node.js security releases; Renovate's
# bump PR is the alert that a new release should be cut.  Global ARG defaults
# are expanded against previously declared global ARGs, so the declaration
# order here matters.
# renovate: datasource=node-version depName=node
ARG NODE_VERSION=26.14.0
ARG DEBIAN_SUITE=trixie
ARG NODE_IMAGE_VERSION=${NODE_VERSION}-${DEBIAN_SUITE}-slim
# renovate: datasource=npm depName=npm
ARG NPM_VERSION=12.2.3
ARG FOUNDRYVTT_CLI_VERSION=3.0.5

# This stage exists solely to track the state of the Debian archives that carry
# security fixes.  BuildKit revalidates remote ADD sources on every build and
# derives their cache key from the fetched content, so patched-base below - and
# everything downstream of it - is invalidated exactly when these archives are
# republished.  Without this, the RUN in patched-base would be cached
# indefinitely and would silently stop applying new security updates.
#
# The InRelease files are architecture independent (~45 KB each) and are only
# bind-mounted, so nothing from this stage is committed to any image layer.
FROM scratch AS archive-state
ARG DEBIAN_SUITE
ADD https://deb.debian.org/debian-security/dists/${DEBIAN_SUITE}-security/InRelease /security
ADD https://deb.debian.org/debian/dists/${DEBIAN_SUITE}-updates/InRelease /updates

# Apply Debian security updates for every downstream stage.  The upstream node
# image's Debian rootfs is built from the main archive only, so fixes published
# to <suite>-security are absent from it until a Debian point release folds
# them into main.  This affects the shipped image and the stages that handle
# credentials and untrusted downloads alike.
FROM node:${NODE_IMAGE_VERSION} AS patched-base
RUN --mount=type=bind,from=archive-state,target=/run/archive-state \
  apt-get update \
  && apt-get upgrade -y --with-new-pkgs \
  && rm -rf /var/lib/apt/lists/*

FROM patched-base AS base
ARG NPM_VERSION
RUN npm install -g npm@${NPM_VERSION}

# Install the Foundry VTT CLI in an isolated stage.  Its classic-level
# dependency ships prebuilt bindings for amd64 and arm64 only; on ppc64le
# node-gyp compiles it from source, which needs a toolchain.  The toolchain
# never leaves this stage — the final stage copies only the installed
# package.  On s390x the CLI is omitted entirely: classic-level's vendored
# LevelDB does not implement atomic pointers for that architecture, so it
# cannot be built (the fvtt wrapper explains this at runtime).  The mkdir
# guarantees the directory the final stage copies always exists.
FROM base AS fvtt-cli-stage
ARG FOUNDRYVTT_CLI_VERSION
ARG TARGETARCH
RUN mkdir -p /usr/local/lib/node_modules/@foundryvtt \
  && if [ "${TARGETARCH}" != "s390x" ]; then \
  apt-get update \
  && apt-get install -y --no-install-recommends g++ make python3 \
  && rm -rf /var/lib/apt/lists/* \
  && npm install -g @foundryvtt/foundryvtt-cli@${FOUNDRYVTT_CLI_VERSION}; \
  fi

FROM base AS compile-typescript-stage

WORKDIR /root

COPY \
  package.json \
  package-lock.json \
  tsconfig.json \
  ./
RUN npm ci && npx tsc --version
COPY /src/*.ts src/
RUN npx tsc
RUN grep -l "#!" dist/*.js | xargs chmod a+x

FROM base AS optional-release-stage

# This stage is optional and will only be executed if the FOUNDRY_RELEASE_URL or
# FOUNDRY_USERNAME and FOUNDRY_PASSWORD secrets are provided.  It will download
# and extract the Foundry VTT release for inclusion in the final stage.

ARG FOUNDRY_RELEASE_URL
ARG FOUNDRY_VERSION

RUN test -n "${FOUNDRY_VERSION}" || { echo "ERROR: FOUNDRY_VERSION must be passed as --build-arg"; exit 1; }

ENV ARCHIVE="foundryvtt-${FOUNDRY_VERSION}.zip"

WORKDIR /root
COPY --from=compile-typescript-stage \
  /root/package.json \
  /root/package-lock.json \
  /root/dist/authenticate.js \
  /root/dist/get_release_url.js \
  /root/dist/logging.js \
  ./
# .placeholder file to mitigate https://github.com/moby/moby/issues/37965
RUN mkdir dist && touch dist/.placeholder

RUN \
  --mount=type=secret,id=foundry_username,required=false \
  --mount=type=secret,id=foundry_password,required=false \
  npm ci --omit=dev && \
  if [ -f /run/secrets/foundry_username ] && [ -f /run/secrets/foundry_password ]; then \
  ./authenticate.js "$(cat /run/secrets/foundry_username)" "$(cat /run/secrets/foundry_password)" cookiejar.json && \
  presigned_url=$(./get_release_url.js --retry 5 cookiejar.json "${FOUNDRY_VERSION}") && \
  DOWNLOAD_URL="${presigned_url}"; \
  elif [ -n "${FOUNDRY_RELEASE_URL}" ]; then \
  DOWNLOAD_URL="${FOUNDRY_RELEASE_URL}"; \
  else \
  echo "No valid credentials or pre-signed URL provided. Skipping pre-installation."; \
  fi && \
  if [ -n "${DOWNLOAD_URL}" ]; then \
  apt-get update && apt-get install -y unzip wget && \
  wget -O ${ARCHIVE} "${DOWNLOAD_URL}" && \
  mkdir -p "dist/resources/app" && \
  unzip -d "dist/resources/app" ${ARCHIVE}; \
  fi

FROM base AS final-stage

ARG CONTAINER_VERSION
ARG FOUNDRY_VERSION
ARG TARGETPLATFORM

RUN test -n "${CONTAINER_VERSION}" || { echo "ERROR: CONTAINER_VERSION must be passed as --build-arg"; exit 1; } ; \
    test -n "${FOUNDRY_VERSION}" || { echo "ERROR: FOUNDRY_VERSION must be passed as --build-arg"; exit 1; }

LABEL com.foundryvtt.version=${FOUNDRY_VERSION}
LABEL org.opencontainers.image.authors="markf+github@geekpad.com"
LABEL org.opencontainers.image.vendor="Geekpad"

ENV FOUNDRY_VERSION=${FOUNDRY_VERSION}
ENV HOME=/home/node

WORKDIR $HOME

COPY --from=optional-release-stage /root/dist/ .
COPY --from=compile-typescript-stage /root/dist/ .
COPY \
  package.json \
  package-lock.json \
  src/backoff.sh \
  src/cache_prune.sh \
  src/check_health.sh \
  src/download_lock.sh \
  src/entrypoint.sh \
  src/env_flag.sh \
  src/foundry-status.sh \
  src/launcher.sh \
  src/lifecycle.sh \
  src/logging.sh \
  src/release_verify.sh \
  src/request_status.sh \
  ./
RUN mkdir -p resources /data \
  && ln -s /home/node/foundry-status.sh /usr/local/bin/foundry-status \
  && chmod a+rx /home/node \
  && chmod a+rwx resources /data \
  && apt-get update && apt-get install -y \
  curl \
  file \
  jq \
  patch \
  sed \
  tzdata \
  unzip \
  && rm -rf /var/lib/apt/lists/* \
  && npm ci --omit=dev && echo ${CONTAINER_VERSION} > image_version.txt \
  && npm uninstall -g npm \
  && rm -rf /usr/local/lib/node_modules/npm

# The Foundry VTT CLI, wrapped by fvtt.sh which pins its configuration to a
# writable, persistent location.  See the "Foundry VTT CLI" section of the
# README for usage.
COPY --from=fvtt-cli-stage /usr/local/lib/node_modules/@foundryvtt /usr/local/lib/node_modules/@foundryvtt
COPY src/fvtt.sh /usr/local/bin/fvtt

VOLUME ["/data"]
# HTTP Server
EXPOSE 30000/tcp
# TURN Server
# Not exposing TURN ports due to bug in Docker.
# See: https://github.com/moby/moby/issues/11185
# EXPOSE 33478/udp
# EXPOSE 49152-65535/udp

USER node
ENTRYPOINT ["./entrypoint.sh"]
CMD ["resources/app/main.mjs", "--port=30000", "--headless", "--noupdate",\
  "--dataPath=/data"]
HEALTHCHECK --start-period=3m --interval=30s --timeout=5s CMD ./check_health.sh
