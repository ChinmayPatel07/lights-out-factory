FROM python:3.12-alpine
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/var/lib/exposure PORT=8080
COPY exposure ./exposure
RUN mkdir -p /var/lib/exposure && python -m compileall -q exposure
EXPOSE 8080
CMD ["python", "-m", "exposure.server"]
