/**
 * A local stand-in for the FastAPI service (127.0.0.1, random port). Tests register handlers
 * per path and inspect exactly what the BFF sent. Nothing here contacts another host.
 */
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";

export type Recorded = {
  method: string;
  path: string;
  query: URLSearchParams;
  headers: IncomingMessage["headers"];
  body: string;
};

export type Route = (req: IncomingMessage, res: ServerResponse, body: string) => void | Promise<void>;

export class MockUpstream {
  readonly requests: Recorded[] = [];
  readonly routes = new Map<string, Route>();
  closedConnections = 0;
  private server: Server | null = null;
  url = "";

  async start(): Promise<void> {
    this.server = createServer(async (req, res) => {
      const chunks: Buffer[] = [];
      for await (const chunk of req) chunks.push(chunk as Buffer);
      const body = Buffer.concat(chunks).toString("utf8");
      const url = new URL(req.url ?? "/", "http://upstream.test");
      this.requests.push({ method: req.method ?? "", path: url.pathname, query: url.searchParams, headers: req.headers, body });
      res.on("close", () => {
        this.closedConnections += 1;
      });
      const route = this.routes.get(`${req.method} ${url.pathname}`) ?? this.routes.get(url.pathname);
      if (!route) {
        json(res, 404, { error: { code: "not_found", message: "not found" } });
        return;
      }
      await route(req, res, body);
    });
    await new Promise<void>((resolve) => this.server?.listen(0, "127.0.0.1", resolve));
    const { port } = this.server?.address() as AddressInfo;
    this.url = `http://127.0.0.1:${port}`;
  }

  reset(): void {
    this.requests.length = 0;
    this.routes.clear();
    this.closedConnections = 0;
  }

  async stop(): Promise<void> {
    this.server?.closeAllConnections();
    await new Promise<void>((resolve) => this.server?.close(() => resolve()));
  }

  on(path: string, route: Route): void {
    this.routes.set(path, route);
  }

  last(): Recorded {
    const r = this.requests.at(-1);
    if (!r) throw new Error("no upstream request was made");
    return r;
  }
}

export function json(res: ServerResponse, status: number, body: unknown, headers: Record<string, string> = {}): void {
  res.writeHead(status, { "Content-Type": "application/json", ...headers });
  res.end(JSON.stringify(body));
}

export function sse(id: number | null, event: string, data: unknown): string {
  return `${id === null ? "" : `id: ${id}\n`}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}
