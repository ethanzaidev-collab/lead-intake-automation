FROM python:3.13-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt -c constraints.txt \
    && useradd --uid 10001 --create-home app && mkdir /data && chown app /data
COPY config config
COPY leadflow leadflow
COPY standins standins
COPY data/sites data/sites
COPY eval/results.json eval/results.json
USER app
EXPOSE 8000
CMD ["uvicorn", "leadflow.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
