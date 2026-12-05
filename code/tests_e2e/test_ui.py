"""Opt-in Playwright tests for AJAX controls, toasts and the log feed."""

from __future__ import annotations

import json

from playwright.sync_api import expect


def _json(route, payload):
    route.fulfill(
        status=200,
        content_type='application/json',
        body=json.dumps(payload),
    )


def test_header_start_shows_toast(page, login):
    posts = []

    def status_stream(route):
        body = 'event: status\ndata: ' + json.dumps({
            'pz_running': False,
            'pz_starting': False,
            'pz_stopping': False,
            'pz_version': 'e2e',
            'update': None,
        }) + '\n\n'
        route.fulfill(status=200, content_type='text/event-stream', body=body)

    def start(route):
        posts.append(route.request.method)
        _json(route, {
            'ok': True,
            'message': 'Starting server (e2e)',
            'level': 'success',
        })

    page.route('**/events/status/**', status_stream)
    page.route('**/server/start/', start)

    login(page)

    expect(page.locator('#pz-toggle-btn')).to_be_visible()
    page.locator('#pz-toggle-btn').click()

    expect(page.locator('.toast-msg').filter(has_text='Starting server (e2e)')).to_be_visible()
    assert posts == ['POST']


def test_logs_feed_appends_new_lines(page, login, base_url):
    def stream(route):
        init = {
            'lines': ['initial line'],
            'total': 1,
            'cursor': 'e2e:1',
            'log_path': '/tmp/pz-server.log',
            'source': 'console',
        }
        append = {
            'lines': ['incremental line'],
            'cursor': 'e2e:2',
            'log_path': '/tmp/pz-server.log',
            'source': 'console',
        }
        body = (
            'event: init\ndata: ' + json.dumps(init) + '\n\n'
            'event: append\ndata: ' + json.dumps(append) + '\n\n'
        )
        route.fulfill(status=200, content_type='text/event-stream', body=body)

    page.route('**/logs/stream/**', stream)

    login(page)
    page.goto(f'{base_url}/logs/')

    expect(page.locator('#logs')).to_contain_text('incremental line', timeout=5000)
