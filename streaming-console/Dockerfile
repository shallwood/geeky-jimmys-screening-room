FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends openssl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY manifest.webmanifest install.js sw.js app-180.png app-192.png app-512.png camera.svg console.py index.html style.css dashboard.js certs.sh ./
USER 1000:1000
CMD ["python","-B","console.py"]
