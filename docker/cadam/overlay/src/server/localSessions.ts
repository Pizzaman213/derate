import { createHash, createHmac, randomBytes, timingSafeEqual } from 'node:crypto';

export const SESSION_COOKIE = 'cadam_session';
export const LOGIN_COOKIE = 'cadam_login';
export const SESSION_IDLE_MS = 8 * 60 * 60 * 1000;
export const SESSION_MAX_MS = 24 * 60 * 60 * 1000;
const BOOTSTRAP_MS = 10 * 60 * 1000;
const MAX_SESSIONS = 256;
const LOGIN_WINDOW_MS = 60 * 1000;
const LOGIN_ATTEMPTS = 8;
const digest = (value: string) => createHash('sha256').update(value).digest('hex');
export function constantEqual(left: string, right: string): boolean {
  return timingSafeEqual(Buffer.from(digest(left), 'hex'), Buffer.from(digest(right), 'hex'));
}
export function credentialVersion(): string {
  return digest(JSON.stringify([process.env.CADAM_USER, process.env.CADAM_PASSWORD]));
}
export function cookieValue(request: Request, name: string): string {
  const values = (request.headers.get('cookie') ?? '').split(';').map(part => part.trim())
    .filter(part => part.startsWith(`${name}=`));
  return values.length === 1 ? values[0]!.slice(name.length + 1) : '';
}
export function authCookie(request: Request, name: string, value: string, maxAge: number): string {
  return `${name}=${value}; Path=/cadam; HttpOnly; SameSite=Strict; Max-Age=${maxAge}${new URL(request.url).protocol === 'https:' ? '; Secure' : ''}`;
}
type Session = { created: number; used: number; version: string; csrf: string; controller: AbortController; timer?: NodeJS.Timeout };
/** Process-local by design: a server restart invalidates all browser sessions. */
export class LocalSessions {
  private readonly secret = randomBytes(32);
  private readonly sessions = new Map<string, Session>();
  private attempts: number[] = [];
  private readonly now: () => number;
  constructor(now: () => number = Date.now) { this.now = now; }
  private revoke(key: string): void {
    const session = this.sessions.get(key);
    if (!session) return;
    this.sessions.delete(key);
    clearTimeout(session.timer);
    session.controller.abort();
  }
  private arm(key: string, session: Session): void {
    clearTimeout(session.timer);
    const remaining = Math.min(session.created + SESSION_MAX_MS, session.used + SESSION_IDLE_MS) - this.now();
    session.timer = setTimeout(() => {
      this.prune();
      if (this.sessions.has(key)) this.arm(key, session);
    }, Math.max(1, remaining));
    session.timer.unref();
  }
  private prune(): void {
    const now = this.now();
    const version = credentialVersion();
    for (const [key, value] of this.sessions) {
      if (now - value.created >= SESSION_MAX_MS || now - value.used >= SESSION_IDLE_MS ||
          value.version !== version) this.revoke(key);
    }
  }
  create(): string {
    this.prune();
    if (this.sessions.size >= MAX_SESSIONS) this.revoke(this.sessions.keys().next().value!);
    const token = randomBytes(32).toString('base64url');
    const key = digest(token);
    const session: Session = { created: this.now(), used: this.now(), version: credentialVersion(), csrf: randomBytes(32).toString('base64url'), controller: new AbortController() };
    this.sessions.set(key, session);
    this.arm(key, session);
    return token;
  }
  session(request: Request): Session | undefined {
    this.prune();
    const token = cookieValue(request, SESSION_COOKIE);
    const value = /^[A-Za-z0-9_-]{43}$/.test(token) ? this.sessions.get(digest(token)) : undefined;
    if (value) { value.used = this.now(); this.arm(digest(token), value); }
    return value;
  }
  logout(request: Request): void { this.revoke(digest(cookieValue(request, SESSION_COOKIE))); }
  requestSignal(request: Request): AbortSignal {
    const session = this.session(request);
    return session ? AbortSignal.any([request.signal, session.controller.signal]) : AbortSignal.abort();
  }
  bootstrap(origin: string): string {
    const payload = `${this.now()}.${randomBytes(24).toString('base64url')}`;
    return `${payload}.${this.signature(payload, origin)}`;
  }
  private signature(payload: string, origin: string): string {
    return createHmac('sha256', this.secret).update(`${origin}\n${payload}`).digest('base64url');
  }
  validBootstrap(request: Request, token: string): boolean {
    if (!constantEqual(cookieValue(request, LOGIN_COOKIE), token)) return false;
    const match = /^(\d{13})\.([A-Za-z0-9_-]{32})\.([A-Za-z0-9_-]{43})$/.exec(token);
    if (!match) return false;
    const age = this.now() - Number(match[1]);
    return age >= 0 && age < BOOTSTRAP_MS && constantEqual(match[3]!, this.signature(`${match[1]}.${match[2]}`, new URL(request.url).origin));
  }
  /** Global, bounded admission: forwarded client-IP headers cannot evade it. */
  reserveLogin(): number {
    const now = this.now();
    this.attempts = this.attempts.filter(time => now - time < LOGIN_WINDOW_MS);
    if (this.attempts.length >= LOGIN_ATTEMPTS) return Math.max(1, Math.ceil((this.attempts[0]! + LOGIN_WINDOW_MS - now) / 1000));
    this.attempts.push(now);
    return 0;
  }
}
// Nitro and TanStack emit separate module copies into the same server process.
// Share the whole owner, not just token lookups: secrets, revocation and timers agree.
const sessionRegistryKey = Symbol.for('cadam.localSessions');
const processRegistry = globalThis as typeof globalThis & { [key: symbol]: LocalSessions | undefined };
export const localSessions = processRegistry[sessionRegistryKey] ??= new LocalSessions();
export function safeNext(value: string | null): string {
  if (!value || !value.startsWith('/cadam') || value.length > 4096 || /[\\\x00-\x20\x7f]/.test(value)) return '/cadam/';
  let decoded: string;
  try { decoded = decodeURIComponent(value); } catch { return '/cadam/'; }
  if (/[\\\x00-\x20\x7f]/.test(decoded) || /%[0-9a-f]{2}/i.test(decoded)) return '/cadam/';
  const url = new URL(value, 'http://cadam.invalid');
  if (url.origin !== 'http://cadam.invalid' || !value.startsWith('/cadam') ||
      (url.pathname !== '/cadam' && !url.pathname.startsWith('/cadam/')) ||
      /^\/cadam\/(login|logout|account)(\/|$)/.test(url.pathname) ||
      /^\/cadam\/(login|logout|account)(\/|\?|#|$)/.test(decoded)) return '/cadam/';
  return `${url.pathname}${url.search}${url.hash}`;
}
