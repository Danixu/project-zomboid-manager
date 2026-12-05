"""Shared Playwright setup for opt-in browser tests.

Run against a disposable/live instance:

    E2E_BASE_URL=http://localhost:8000 \
    E2E_USERNAME=pjadmin E2E_PASSWORD=pjadmin \
    pytest tests_e2e -q
"""

from __future__ import annotations

import os

import pytest

BASE_URL = os.environ.get('E2E_BASE_URL', 'http://localhost:8000').rstrip('/')
USERNAME = os.environ.get('E2E_USERNAME', 'pjadmin')
PASSWORD = os.environ.get('E2E_PASSWORD', 'pjadmin')


@pytest.fixture(scope='session')
def base_url() -> str:
    return BASE_URL


@pytest.fixture
def login():
    def do_login(page):
        page.goto(f'{BASE_URL}/login/')
        page.fill('input[name="username"]', USERNAME)
        page.fill('input[name="password"]', PASSWORD)
        page.click('button[type="submit"]')
        page.wait_for_load_state('networkidle')

    return do_login


@pytest.fixture
def logged_in_page(page, login):
    login(page)
    return page
