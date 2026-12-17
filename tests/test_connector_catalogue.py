import asyncio

import pytest

from connectors import MCPConnection


def connection(pages):
    client = MCPConnection({'id': 'fixture', 'url': 'http://localhost/fixture'})
    requests = []
    async def request(method, params=None, notification=False):
        requests.append((method, params))
        if method == 'initialize': return {'protocolVersion': '2025-06-18'}
        if notification: return None
        return pages.pop(0)
    client.request = request
    return client, requests


def test_all_pages_of_connector_tools_are_available_for_review():
    client, calls = connection([
        {'tools': [{'name': 'first', 'inputSchema': {}}], 'nextCursor': 'page2'},
        {'tools': [{'name': 'second', 'inputSchema': {}}]},
    ])
    assert [row['name'] for row in asyncio.run(client.connect())] == ['first', 'second']
    assert calls[-1] == ('tools/list', {'cursor': 'page2'})


@pytest.mark.parametrize('pages', [
    [{'tools': [None]}],
    [{'tools': [{'name': 'bad', 'inputSchema': 'not an object'}]}],
    [{'tools': [{'name': 'bad', 'inputSchema': {}, 'description': 42}]}],
    [{'tools': [{'name': 'same', 'inputSchema': {}}, {'name': 'same', 'inputSchema': {}}]}],
    [{'tools': [], 'nextCursor': 'repeat'}, {'tools': [], 'nextCursor': 'repeat'}],
])
def test_malformed_connector_catalogue_fails_before_reaching_ui(pages):
    client, _ = connection(pages)
    with pytest.raises(ValueError):
        asyncio.run(client.connect())
    assert client.tools == []
