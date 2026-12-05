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

    def status(route):
        _json(route, {
            'pz_running': False,
            'pz_starting': False,
            'pz_stopping': False,
            'pz_version': 'e2e',
            'update': None,
        })

    def start(route):
        posts.append(route.request.method)
        _json(route, {
            'ok': True,
            'message': 'Starting server (e2e)',
            'level': 'success',
        })

    page.route('**/server-status/**', status)
    page.route('**/server/start/', start)

    login(page)

    expect(page.locator('#pz-toggle-btn')).to_be_visible()
    page.locator('#pz-toggle-btn').click()

    expect(page.locator('.toast-msg').filter(has_text='Starting server (e2e)')).to_be_visible()
    assert posts == ['POST']


def test_logs_feed_appends_new_lines(page, login, base_url):
    def feed(route):
        if 'cursor=' in route.request.url:
            _json(route, {
                'lines': ['incremental line'],
                'cursor': 'e2e:2',
                'reset': False,
                'total': None,
                'shown': 1,
                'log_path': '/tmp/pz-server.log',
                'source': 'console',
                'available': True,
            })
        else:
            _json(route, {
                'lines': ['initial line'],
                'cursor': 'e2e:1',
                'reset': True,
                'total': 1,
                'shown': 1,
                'has_more': False,
                'next_lines': 300,
                'log_path': '/tmp/pz-server.log',
                'source': 'console',
                'available': True,
            })

    page.route('**/logs/feed/**', feed)

    login(page)
    page.goto(f'{base_url}/logs/')

    expect(page.locator('#logs')).to_contain_text('incremental line', timeout=5000)
