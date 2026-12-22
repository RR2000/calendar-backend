# One worker with threads: the data lives in Radicale, the introspection cache is per process.
bind = ["0.0.0.0:8080"]
workers = 1
threads = 8
worker_class = "gthread"
timeout = 30
graceful_timeout = 10
# no access log here: nginx of calendar-app and swag keep one, without paths (the callback carries the sign-in code)
accesslog = None
errorlog = "-"
loglevel = "info"
worker_tmp_dir = "/dev/shm"  # noqa: S108 - in memory, the file system is read-only
