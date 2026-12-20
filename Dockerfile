FROM python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e
# Refresh affected Alpine packages until the pinned base incorporates the fixes.
# Keep the time-dependent apk transaction log out of the image layer.
RUN --mount=type=tmpfs,target=/var/log apk --no-cache upgrade busybox busybox-binsh ssl_client sqlite-libs
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --no-compile --only-binary=:all: --require-hashes -r requirements.txt && pip uninstall -y pip
COPY src /app/src
USER 65532:65532
EXPOSE 8080
CMD ["python", "-m", "src.server"]
