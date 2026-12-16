#!/bin/sh

wait-for-it db:5432 -- wait-for-it redis:6379;

if [ "$ENV" = "dev" ]; then
    # Embedded beat for the periodic tasks, run it separately in production
    watchmedo auto-restart -d . --recursive -p '*.py' -- celery -A alexandria worker -B -s /tmp/celerybeat-schedule -l INFO -E -O fair;
else
    celery -A alexandria worker -l INFO -E -O fair;
fi
