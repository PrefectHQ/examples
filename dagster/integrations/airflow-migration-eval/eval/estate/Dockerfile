# Extends the official image the way Airflow's docs recommend (not _PIP_ADDITIONAL_REQUIREMENTS).
FROM apache/airflow:2.11.0-python3.12
COPY requirements.txt /requirements.txt
RUN pip install --no-cache-dir "apache-airflow==2.11.0" -r /requirements.txt \
    --constraint "https://raw.githubusercontent.com/apache/airflow/constraints-2.11.0/constraints-3.12.txt"
# The base image already runs as the unprivileged airflow user (UID 50000); state it explicitly.
USER airflow
