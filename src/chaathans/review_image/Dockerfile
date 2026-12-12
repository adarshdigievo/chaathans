FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS node
FROM ghcr.io/astral-sh/uv@sha256:4cac394b6b72846f8a85a7a0e577c6d61d4e17fe2ccee65d9451a8b3c9efb4ac AS uv
FROM python:3.13-bookworm@sha256:24350ce1cdf71fde4eb3d42047cb2e822b461d9ec32308138e0fec7d450c4135
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
COPY --from=uv /uv /usr/local/bin/uv
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
COPY install.py /opt/chaathans/install.py
RUN python -I /opt/chaathans/install.py
COPY guest.py gateway.py /opt/chaathans/
RUN chmod 0644 /opt/chaathans/guest.py /opt/chaathans/gateway.py && git config --system url."http://127.0.0.1:5319/git/".insteadOf https://github.com/
RUN useradd --uid 1000 --create-home reviewer && mkdir /work /ipc && chown reviewer /work
ENV HOME=/home/reviewer PATH=/usr/local/bin:/usr/bin:/bin
WORKDIR /work
USER reviewer
CMD ["sleep","infinity"]
