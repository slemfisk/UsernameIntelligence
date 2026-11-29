import { afterEach, describe, expect, it } from "vitest";

import { ConfigError, resetServerConfig, serverConfig } from "@/lib/server/config";
import { hashPassword, verifyPassword } from "@/lib/server/password";
import { AttemptLimiter } from "@/lib/server/rate-limit";
import { createSession, csrfTokenFor, readCookie, verifyCsrfToken, verifySession } from "@/lib/server/session";

const SECRET = "unit-test-secret-0123456789abcdef0123456789";

describe("sessions", () => {
  it("round-trips and expires", async () => {
    const now = Date.UTC(2026, 10, 29);
    const { value, session } = await createSession(SECRET, 1, now);
    expect(await verifySession(value, SECRET, now)).toEqual(session);
    expect(await verifySession(value, SECRET, now + 3601_000)).toBeNull();
  });

  it("rejects other secrets, truncation and garbage", async () => {
    const { value } = await createSession(SECRET, 1);
    expect(await verifySession(value, `${SECRET}x`)).toBeNull();
    expect(await verifySession(value.slice(0, -4), SECRET)).toBeNull();
    for (const bad of ["", "a.b", "a.b.c", "!!!.???", "x".repeat(600), undefined]) {
      expect(await verifySession(bad, SECRET)).toBeNull();
    }
  });

  it("cookies carry only a random ID and an expiry", async () => {
    const { value } = await createSession(SECRET, 1);
    const payload = JSON.parse(Buffer.from(value.split(".")[0] ?? "", "base64url").toString());
    expect(Object.keys(payload).sort()).toEqual(["exp", "sid", "v"]);
  });

  it("CSRF tokens are bound to their session", async () => {
    const a = await createSession(SECRET, 1);
    const b = await createSession(SECRET, 1);
    const token = await csrfTokenFor(a.session, SECRET);
    expect(await verifyCsrfToken(token, a.session, SECRET)).toBe(true);
    expect(await verifyCsrfToken(token, b.session, SECRET)).toBe(false);
    expect(await verifyCsrfToken(null, a.session, SECRET)).toBe(false);
    expect(await verifyCsrfToken("x".repeat(200), a.session, SECRET)).toBe(false);
    // the CSRF token is not a session signature (different HMAC label)
    expect(await verifySession(`${a.value.split(".")[0]}.${token}`, SECRET)).toBeNull();
  });

  it("reads cookies by exact name", () => {
    expect(readCookie("a=1; __Host-ui_session=xyz; b=2", "__Host-ui_session")).toBe("xyz");
    expect(readCookie("x__Host-ui_session=evil", "__Host-ui_session")).toBeUndefined();
    expect(readCookie(null, "a")).toBeUndefined();
  });
});

describe("passwords", () => {
  it("verifies scrypt hashes", async () => {
    const hash = await hashPassword("s3cret password", 2 ** 10);
    expect(hash).toMatch(/^scrypt\$1024\$8\$1\$/);
    expect(await verifyPassword("s3cret password", hash)).toBe(true);
    expect(await verifyPassword("s3cret Password", hash)).toBe(false);
  });

  it("refuses malformed hashes and absurd cost parameters", async () => {
    for (const bad of ["", "plain", "bcrypt$x", "scrypt$9999999999$8$1$c2FsdA$aGFzaA", "scrypt$1024$999$1$c2FsdA$aGFzaA"]) {
      expect(await verifyPassword("x", bad)).toBe(false);
    }
  });
});

describe("configuration", () => {
  const saved = { ...process.env };
  afterEach(() => {
    process.env = { ...saved };
    resetServerConfig();
  });

  function setEnv(over: Record<string, string | undefined>) {
    process.env = { ...saved, ...over };
    resetServerConfig();
  }

  it("fails closed and never echoes secret values", () => {
    setEnv({ UI_API_TOKEN: "short-secret-value", UI_SESSION_SECRET: undefined, UI_PASSWORD_HASH: "nope" });
    expect(() => serverConfig()).toThrow(ConfigError);
    try {
      serverConfig();
    } catch (e) {
      expect(String(e)).toContain("UI_API_TOKEN");
      expect(String(e)).not.toContain("short-secret-value");
    }
  });

  it.each(["http://api.test/path", "ftp://api.test", "http://user:pw@api.test", "http://api.test/?x=1", "not a url"])(
    "rejects API base URL %s",
    (url) => {
      setEnv({
        UI_API_BASE_URL: url,
        UI_API_TOKEN: "t".repeat(40),
        UI_SESSION_SECRET: "s".repeat(40),
        UI_PASSWORD_HASH: "scrypt$1024$8$1$c2FsdA$aGFzaA",
      });
      expect(() => serverConfig()).toThrow(/UI_API_BASE_URL/);
    },
  );
});

describe("login attempt limiter", () => {
  it("blocks after the budget and recovers after the window", () => {
    const limiter = new AttemptLimiter(2, 1000);
    expect([limiter.hit("a", 0), limiter.hit("a", 1), limiter.hit("a", 2)]).toEqual([null, null, 1]);
    expect(limiter.hit("b", 2)).toBeNull();
    expect(limiter.hit("a", 1000)).toBeNull();
  });

  it("bounds its key table", () => {
    const limiter = new AttemptLimiter(1, 1000, 10);
    for (let i = 0; i < 100; i++) limiter.hit(`k${i}`, 0);
    expect((limiter as unknown as { windows: Map<string, unknown> }).windows.size).toBe(10);
  });
});
