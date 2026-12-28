"""The only way out of the container of an agent: a fixed way to the gateway.

    python relay.py <host> <port>

Runs in a container of its own, which is in the network of the agent and has another
one that leads to the host. It copies bytes to that one target and never looks at them,
so nothing that a client says can lead anywhere else. Standard library only: the image
has nothing more.
"""

import asyncio
import signal
import sys

LISTEN_PORT = 8080


async def start(
    host: str, port: int, listen_host: str = "0.0.0.0", listen_port: int = LISTEN_PORT
) -> asyncio.Server:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            far_reader, far_writer = await asyncio.open_connection(host, port)
        except OSError as e:
            print(f"The gateway cannot be reached: {e}", file=sys.stderr, flush=True)
            writer.close()
            return
        ways = [
            asyncio.create_task(_copy(reader, far_writer)),
            asyncio.create_task(_copy(far_reader, writer)),
        ]
        try:
            # When one side hangs up the other has to notice.
            await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for way in ways:
                way.cancel()
            far_writer.close()
            writer.close()

    return await asyncio.start_server(serve, listen_host, listen_port)


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass  # One side is gone, and that ends the connection.


async def main(host: str, port: int) -> None:
    server = await start(host, port)
    await server.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) != 3 or not sys.argv[2].isdigit():
        sys.exit("Usage: relay.py <host> <port>")
    # The first process of a container ignores SIGTERM unless it says what to do.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    asyncio.run(main(sys.argv[1], int(sys.argv[2])))
