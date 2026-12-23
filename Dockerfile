FROM python:3.13-slim

RUN apt-get update && apt-get install -y openssh-client bash curl tar

WORKDIR /app
COPY main.py servers.toml ./
COPY bash_scripts/ ./bash_scripts/

RUN pip install --no-cache-dir "asyncssh>=2.21.0"

CMD ["python", "main.py"]