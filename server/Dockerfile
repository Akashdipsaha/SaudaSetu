# What SaudaSetu needs to run: Python, Node.js, git and the libraries of Chrome.
# The app itself is NOT in here. It is cloned from GitHub into the volume at the
# first start, so the Update button works and this image rarely has to change.
FROM node:24-bookworm-slim AS node

FROM python:3.13-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git procps tzdata unzip xz-utils bzip2 \
      fonts-dejavu-core fonts-liberation \
      libasound2 libatk-bridge2.0-0 libatk1.0-0 libcairo2 libcups2 libdbus-1-3 libdrm2 \
      libgbm1 libglib2.0-0 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 libxcomposite1 \
      libxdamage1 libxext6 libxfixes3 libxkbcommon0 libxrandr2 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && useradd --create-home --uid 1000 app && install -d -o app -g app /data
COPY --chmod=755 entrypoint.sh /entrypoint.sh
# a copy made on Windows may have Windows line ends, which sh cannot run
RUN sed -i 's/\r$//' /entrypoint.sh
USER app
WORKDIR /data
ENV PYTHONUNBUFFERED=1 PATH=/data/venv/bin:$PATH
ENTRYPOINT ["/entrypoint.sh"]
CMD ["run"]
