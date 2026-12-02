FROM python:3.12-slim

WORKDIR /app

COPY watcher.py notifiers.py mock_listings.py config.py demo.py watcher.toml ./

RUN useradd --create-home watcher && chown -R watcher:watcher /app
USER watcher

EXPOSE 8080

CMD ["python3", "watcher.py", "--config", "watcher.toml"]
