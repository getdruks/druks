import base64
import json
import subprocess
from pathlib import Path

from druks.browser import sessions

RELAY_SCRIPT = """
const dns = require("node:dns/promises");
const http = require("node:http");
const { relay: relayPath, scheme, names, requests } = JSON.parse(process.argv[1]);
const { startProxyRelay } = require(relayPath);

dns.lookup = async (name) => {
  if (!names[name]) {
    throw Object.assign(new Error(`getaddrinfo ENOTFOUND ${name}`), { code: "ENOTFOUND" });
  }
  return names[name].map((address) => ({ address, family: 4 }));
};

function send(port, [method, target]) {
  const host = method === "CONNECT" ? target : new URL(target).host;
  return new Promise((resolve, reject) => {
    const request = http.request({
      host: "127.0.0.1", port, method, path: target, headers: { Host: host }, agent: false,
    });
    request.on("connect", (response, socket) => {
      socket.destroy();
      resolve(response.statusCode);
    });
    request.on("response", (response) => {
      response.resume();
      resolve(response.statusCode);
    });
    request.on("error", reject);
    request.end();
  });
}

(async () => {
  const received = [];
  const record = (request) => received.push([
    request.method,
    request.url,
    request.headers.host,
    request.headers["proxy-authorization"] || null,
  ]);
  const proxy = http.createServer((request, response) => {
    record(request);
    response.end("page");
  });
  proxy.on("connect", (request, socket) => {
    record(request);
    socket.end("HTTP/1.1 200 Connection Established\\r\\n\\r\\n");
  });
  await new Promise((resolve) => proxy.listen(0, "127.0.0.1", resolve));
  try {
    const proxyUrl = new URL(`${scheme}127.0.0.1:${proxy.address().port}`);
    const relay = await startProxyRelay(proxyUrl);
    const statuses = [];
    for (const request of requests) {
      statuses.push(await send(relay.address().port, request));
    }
    relay.closeAllConnections();
    relay.close();
    console.log(JSON.stringify({ statuses, received }));
  } catch (error) {
    console.log(JSON.stringify({ error: error.message }));
  } finally {
    proxy.closeAllConnections();
    proxy.close();
  }
})();
"""


def send_through_relay(
    requests: list[list[str]], *, names: dict[str, list[str]] | None = None, scheme: str = "http://"
) -> dict:
    """Send ``requests``, each a method and a target, through a relay in front of a fake
    proxy on 127.0.0.1 whose URL starts with ``scheme``. The relay finds the addresses of
    a name in ``names``. Return the status of each request and each request that the
    proxy got."""
    values = {
        "relay": str(Path(sessions.__file__).with_name("session-relay")),
        "scheme": scheme,
        "names": names or {},
        "requests": requests,
    }
    printed = subprocess.run(
        ["node", "-e", RELAY_SCRIPT, json.dumps(values)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(printed.stdout)


def test_relay_refuses_a_blocked_address_and_passes_the_next_request():
    blocked = [
        ["GET", "http://10.0.0.5/admin"],
        ["CONNECT", "192.168.1.10:443"],
        ["CONNECT", "169.254.169.254:80"],
        ["GET", "http://224.0.0.1/"],
        # The relay reads each form of an IPv4 address, as a URL does.
        ["CONNECT", "0x7f.1:443"],
        ["CONNECT", "[2001:db8::1]:443"],
        ["GET", "http://[::ffff:93.184.216.34]/"],
    ]
    allowed = [["GET", "http://93.184.216.34/"], ["CONNECT", "93.184.216.34:443"]]

    result = send_through_relay(blocked + allowed)

    assert result["statuses"] == [403] * len(blocked) + [200, 200]
    assert result["received"] == [
        ["GET", "http://93.184.216.34/", "93.184.216.34", None],
        ["CONNECT", "93.184.216.34:443", "93.184.216.34:443", None],
    ]


def test_relay_refuses_a_name_with_a_blocked_address_or_with_none():
    names = {
        "intranet.example": ["192.168.1.10"],
        "mixed.example": ["93.184.216.34", "10.0.0.5"],
    }

    result = send_through_relay(
        [
            ["CONNECT", "intranet.example:443"],
            ["GET", "http://mixed.example/"],
            ["CONNECT", "nowhere.example:443"],
        ],
        names=names,
    )

    assert result == {"statuses": [403, 403, 403], "received": []}


def test_relay_gives_the_proxy_the_checked_address_of_a_name():
    names = {"atlas.example": ["93.184.216.34", "93.184.216.35"]}

    result = send_through_relay(
        [["CONNECT", "atlas.example:443"], ["GET", "http://atlas.example:8080/catalog?page=2"]],
        names=names,
    )

    assert result["statuses"] == [200, 200]
    assert result["received"] == [
        ["CONNECT", "93.184.216.34:443", "93.184.216.34:443", None],
        # The site still gets its name.
        ["GET", "http://93.184.216.34:8080/catalog?page=2", "atlas.example:8080", None],
    ]


def test_relay_sends_the_credentials_of_the_proxy_url():
    result = send_through_relay([["CONNECT", "93.184.216.34:443"]], scheme="http://person:p%40ss@")

    [(_, _, _, authorization)] = result["received"]
    assert authorization == f"Basic {base64.b64encode(b'person:p@ss').decode()}"


def test_relay_refuses_a_proxy_that_is_not_http():
    result = send_through_relay([], scheme="socks5://")

    assert result == {
        "error": "The browser cannot use a socks5:// proxy. "
        "Set browser.proxy to an http or https proxy."
    }
