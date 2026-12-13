FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends openssl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY camera.svg console.py index.html style.css dashboard.js certs.sh ./
USER 1000:1000
CMD ["python","-B","console.py"]
