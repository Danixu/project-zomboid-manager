FROM python:3.14-alpine

RUN apk update \
  && apk add \
    build-base

RUN mkdir /app
WORKDIR /app

COPY code/requirements.txt .
RUN pip install -r requirements.txt

ENV PYTHONUNBUFFERED 1
COPY code .