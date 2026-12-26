"""Agent-first baked-in Open-Source Chromium browser engine with Vault credential automation.

Built directly on Dock T(w)oo's embedded QtWebEngine Chromium runtime so zero external
browser installations are required across macOS, Windows, and Linux.

Key capabilities:
- Persistent Chromium profile (`ForcePersistentCookies`, `localStorage`, IndexedDB) shared
  between interactive in-app tabs, AI agents, and scheduled workflows.
- Encrypted Vault credential bridge (`VaultStorageManager`, AES-256-GCM):
  - Captures user logins submitted in the in-app Chromium browser into Vault (never sent to LLMs).
  - Auto-fills and logs into saved domains (e.g. VPN portals, Medium, YouTube, dashboards)
    with strict origin verification and zero plaintext secret exposure in agent outputs or logs.
- Agent-optimized DOM bridge:
  - Compact interactive control indexing (`data-dock-agent-id`), clean reader-mode text extraction,
    platform-aware Medium / YouTube / SERP parsers, third-party ad/tracker blocking, and
    non-blocking JS dialog handling.
- Strict human-gate safety:
  - Detects first-time login walls, MFA prompts, and CAPTCHA / anti-bot verification gates.
  - Never attempts to click, solve, wait out, or bypass CAPTCHAs or anti-bot challenges; instead
    surfaces the visible in-app Chromium window so the user can complete them directly.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote_plus, urljoin, urlsplit
import uuid

from PySide6.QtCore import (
    QEventLoop,
    QFile,
    QIODevice,
    QObject,
    QThread,
    QTimer,
    QUrl,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtWidgets import QApplication

from dock_twoo.vault.models import CustomField, VaultItem
from dock_twoo.vault.storage import VaultStorageManager


BLOCKED_TRACKER_DOMAINS = (
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "google-analytics.com",
    "googletagmanager.com",
    "scorecardresearch.com",
    "taboola.com",
    "outbrain.com",
    "hotjar.com",
    "adnxs.com",
    "criteo.com",
)


AGENT_DOM_SCRIPT = r"""
(function() {
  if (window.__dockTwooAgentInstalled) return;
  window.__dockTwooAgentInstalled = true;

  function visible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  }

  function cleanText(str, limit) {
    const s = String(str || '').replace(/\s+/g, ' ').trim();
    return limit ? s.slice(0, limit) : s;
  }

  function labelFor(el) {
    if (!el) return '';
    const aria = el.getAttribute && (el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('placeholder'));
    if (aria) return cleanText(aria, 160);
    if (el.id) {
      try {
        const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
        if (lbl && lbl.innerText) return cleanText(lbl.innerText, 160);
      } catch (_) {}
    }
    const parentLabel = el.closest && el.closest('label');
    if (parentLabel && parentLabel.innerText) return cleanText(parentLabel.innerText, 160);
    return cleanText(el.innerText || el.textContent || el.name || el.value || '', 160);
  }

  function detectHumanChallenge() {
    const html = (document.documentElement && document.documentElement.innerHTML || '').toLowerCase();
    const bodyText = cleanText(document.body && document.body.innerText || '', 8000).toLowerCase();
    if (
      document.querySelector('.g-recaptcha, .h-captcha, .cf-turnstile, iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare.com"]') ||
      bodyText.includes('verify you are human') ||
      bodyText.includes('unusual traffic from your computer network') ||
      bodyText.includes('complete the security check to access')
    ) {
      return { detected: true, kind: 'captcha_or_human_verification' };
    }
    const otp = document.querySelector('input[autocomplete="one-time-code"], input[name*="otp" i], input[name*="totp" i], input[name*="2fa" i], input[id*="otp" i]');
    if (otp && visible(otp)) {
      return { detected: true, kind: 'mfa_verification' };
    }
    return { detected: false, kind: '' };
  }

  function detectAuthState() {
    const pwInputs = Array.from(document.querySelectorAll('input[type="password"]')).filter(visible);
    const userInputs = Array.from(document.querySelectorAll(
      'input[type="email"], input[autocomplete="username"], input[name*="user" i], input[name*="email" i], input[name*="login" i], input[id*="user" i], input[id*="email" i]'
    )).filter(visible);
    const challenge = detectHumanChallenge();
    const bodyText = cleanText(document.body && document.body.innerText || '', 6000).toLowerCase();
    const logoutControl = Array.from(document.querySelectorAll('a, button, [role="button"]')).some(function(el) {
      const t = cleanText(el.innerText || el.getAttribute('aria-label') || '', 80).toLowerCase();
      return t === 'sign out' || t === 'log out' || t === 'logout' || t === 'disconnect' || t.includes('connected to vpn');
    });
    const signInGate = pwInputs.length > 0 || (
      userInputs.length > 0 && (bodyText.includes('sign in') || bodyText.includes('log in') || bodyText.includes('password'))
    );
    return {
      has_password_field: pwInputs.length > 0,
      has_username_field: userInputs.length > 0,
      has_login_form: signInGate,
      authenticated_indicator: logoutControl,
      human_challenge: challenge.detected,
      challenge_kind: challenge.kind
    };
  }

  function extractPlatformMeta() {
    const meta = {};
    const getMeta = function(sel) {
      const m = document.querySelector(sel);
      return m ? cleanText(m.getAttribute('content') || '', 500) : '';
    };
    meta.description = getMeta('meta[name="description"]') || getMeta('meta[property="og:description"]');
    meta.site_name = getMeta('meta[property="og:site_name"]');
    meta.author = getMeta('meta[name="author"]') || getMeta('meta[property="article:author"]');
    const host = (window.location.hostname || '').toLowerCase();
    if (host.includes('youtube.com')) {
      meta.platform = 'youtube';
      const ch = document.querySelector('#channel-name, ytd-channel-name, [itemprop="author"] [itemprop="name"]');
      if (ch) meta.channel = cleanText(ch.innerText || ch.getAttribute('content') || '', 160);
      const desc = document.querySelector('#description-inline-expander, #description, meta[name="description"]');
      if (desc) meta.video_description = cleanText(desc.innerText || desc.getAttribute && desc.getAttribute('content') || '', 3000);
      const vids = [];
      document.querySelectorAll('ytd-video-renderer, ytd-rich-item-renderer, ytd-compact-video-renderer').forEach(function(card) {
        const a = card.querySelector('a#video-title, a#video-title-link');
        if (a && a.href && vids.length < 15) {
          vids.push({ title: cleanText(a.innerText || a.title || '', 200), url: a.href });
        }
      });
      if (vids.length) meta.videos = vids;
    } else if (host.includes('medium.com') || meta.site_name.toLowerCase() === 'medium') {
      meta.platform = 'medium';
      const paywall = cleanText(document.body && document.body.innerText || '', 5000).toLowerCase();
      meta.member_wall = paywall.includes('member-only story') && (paywall.includes('sign in') || paywall.includes('become a member'));
    }
    return meta;
  }

  function extractSearchResults() {
    const results = [];
    const seen = new Set();
    const host = (window.location.hostname || '').toLowerCase();
    const addResult = function(title, href, snippet) {
      if (!href || !title) return;
      const cleanTitle = cleanText(title, 220);
      if (!cleanTitle || cleanTitle.toLowerCase() === 'read more') return;
      try {
        const u = new URL(href, window.location.href);
        if (!['http:', 'https:'].includes(u.protocol)) return;
        let finalUrl = u.href;
        if (u.hostname.includes('google.')) {
          if (u.pathname === '/url' && (u.searchParams.get('q') || u.searchParams.get('url'))) {
            finalUrl = u.searchParams.get('q') || u.searchParams.get('url');
          } else if (u.pathname.startsWith('/goto') && u.searchParams.get('url')) {
            finalUrl = u.href;
          } else if (host.includes('google.')) {
            return;
          }
        }
        if (u.hostname.includes('duckduckgo.')) {
          if (u.searchParams.get('uddg')) {
            finalUrl = u.searchParams.get('uddg');
          } else if (host.includes('duckduckgo.')) {
            return;
          }
        }
        if (seen.has(finalUrl)) return;
        seen.add(finalUrl);
        results.push({
          title: cleanTitle,
          url: finalUrl,
          snippet: cleanText(snippet || '', 360)
        });
      } catch (_) {}
    };

    // 1. DuckDuckGo 2026 organic title links
    document.querySelectorAll('article[data-testid="result"]').forEach(function(item) {
      const a = item.querySelector('a[data-testid="result-title-a"], h2 a[href]');
      const sn = item.querySelector('[data-result="snippet"], [data-testid="result-snippet"]');
      if (a) addResult(a.innerText, a.href, sn ? sn.innerText : item.innerText);
    });

    // 2. Google 2026 primary organic web results first (a[jsname="UWckNb"]), then broader #search / div.g / generic SERPs
    document.querySelectorAll('#rso a[jsname="UWckNb"][href]').forEach(function(node) {
      const h3 = node.querySelector('h3, [role="heading"]');
      const card = node.closest('[data-hveid], div.g, .MjjYud') || node.parentElement;
      const sn = card && card.querySelector('.VwiC3b, [data-sncf], .IsZvec');
      addResult(h3 ? h3.innerText : node.innerText, node.href, sn ? sn.innerText : (card ? card.innerText : ''));
    });

    document.querySelectorAll('#search a[href], div.g, div[data-sokoban-container], .result, .web-result, .search-result, [data-search-result]').forEach(function(node) {
      if (node.tagName === 'A') {
        const h3 = node.querySelector('h3, [role="heading"]');
        if (!h3 && node.getAttribute('jsname') !== 'UWckNb') return;
        const card = node.closest('[data-hveid], div.g, .MjjYud') || node.parentElement;
        const sn = card && card.querySelector('.VwiC3b, [data-sncf], .IsZvec');
        addResult(h3 ? h3.innerText : node.innerText, node.href, sn ? sn.innerText : (card ? card.innerText : ''));
        return;
      }
      const a = node.querySelector('a[data-testid="result-title-a"], a[jsname="UWckNb"], h3 a[href], a.result__a[href], a[href]');
      const h = node.querySelector('h3, h2, .result__title, .result-title');
      const sn = node.querySelector('.VwiC3b, [data-sncf], .result__snippet, .result-snippet, p');
      if (a) {
        addResult((h && h.innerText) || a.innerText, a.href, sn && sn.innerText);
      }
    });

    if (!results.length) {
      document.querySelectorAll('a[href] h3, h3 a[href], a.result__a[href]').forEach(function(node) {
        const a = node.tagName === 'A' ? node : node.closest('a');
        if (a) {
          const box = a.closest('div, li, article');
          addResult(node.innerText || a.innerText, a.href, box ? box.innerText : '');
        }
      });
    }
    return results.slice(0, 15);
  }

  function extractReaderText(maxChars) {
    const root = document.querySelector('article, main, [role="main"], #content, .postArticle-content') || document.body;
    if (!root) return '';
    const clone = root.cloneNode(true);
    clone.querySelectorAll('script, style, noscript, svg, nav, footer, aside, [aria-hidden="true"]').forEach(function(n) {
      n.remove();
    });
    const raw = (clone.innerText || clone.textContent || '').replace(/\n[ \t]+\n/g, '\n\n').replace(/\n{3,}/g, '\n\n').trim();
    return raw.slice(0, maxChars || 24000);
  }

  function indexInteractiveElements(limit) {
    const maxItems = limit || 80;
    const nodes = document.querySelectorAll('input, textarea, select, button, a[href], [role="button"], [contenteditable="true"]');
    const items = [];
    let nextId = 1;
    for (let i = 0; i < nodes.length && items.length < maxItems; i++) {
      const el = nodes[i];
      if (!visible(el)) continue;
      const tag = (el.tagName || '').toLowerCase();
      const type = ((el.getAttribute && el.getAttribute('type')) || '').toLowerCase();
      if (type === 'hidden') continue;
      const aid = String(nextId++);
      el.setAttribute('data-dock-agent-id', aid);
      const entry = {
        id: aid,
        tag: tag,
        type: type || (tag === 'a' ? 'link' : tag),
        name: cleanText(el.name || el.id || '', 80),
        label: labelFor(el),
        disabled: Boolean(el.disabled)
      };
      if (tag === 'a' && el.href) entry.href = el.href;
      // Never read or expose password field values in DOM snapshots.
      if ((tag === 'input' || tag === 'textarea' || tag === 'select') && type !== 'password') {
        entry.value = cleanText(el.value || '', 120);
      }
      items.push(entry);
    }
    return items;
  }

  function setInputValue(el, val) {
    const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    const desc = proto && Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) {
      desc.set.call(el, val);
    } else {
      el.value = val;
    }
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  }

  function findTarget(target) {
    if (!target) return null;
    const s = String(target).trim();
    if (/^\d+$/.test(s)) {
      const byId = document.querySelector('[data-dock-agent-id="' + s + '"]');
      if (byId) return byId;
    }
    try {
      const byCss = document.querySelector(s);
      if (byCss) return byCss;
    } catch (_) {}
    const needle = s.toLowerCase();
    const candidates = Array.from(document.querySelectorAll('button, a[href], input, textarea, select, [role="button"]')).filter(visible);
    return candidates.find(function(el) {
      return labelFor(el).toLowerCase() === needle || (el.name || '').toLowerCase() === needle || (el.id || '').toLowerCase() === needle;
    }) || candidates.find(function(el) {
      return labelFor(el).toLowerCase().includes(needle);
    }) || null;
  }

  // Hook user-submitted login forms over local Qt WebChannel for encrypted Vault storage
  function installVaultCapture() {
    document.addEventListener('submit', function(ev) {
      if (!ev.isTrusted) return; // Capture interactive user logins only
      const form = ev.target;
      if (!form || !form.querySelectorAll) return;
      const pw = form.querySelector('input[type="password"]');
      if (!pw || !pw.value) return;
      const user = form.querySelector(
        'input[type="email"], input[autocomplete="username"], input[name*="user" i], input[name*="email" i], input[name*="login" i], input[type="text"]'
      );
      const username = user ? String(user.value || '').trim() : '';
      if (window.__dockVaultBridge && typeof window.__dockVaultBridge.captureLogin === 'function') {
        window.__dockVaultBridge.captureLogin(window.location.href, username, pw.value, document.title || '');
      }
    }, true);
  }

  if (typeof qt !== 'undefined' && qt.webChannelTransport && typeof QWebChannel !== 'undefined') {
    try {
      new QWebChannel(qt.webChannelTransport, function(channel) {
        window.__dockVaultBridge = channel.objects.dockVault;
      });
    } catch (_) {}
  }
  installVaultCapture();

  window.__dockTwooAgent = {
    snapshot: function(opts) {
      opts = opts || {};
      const headings = Array.from(document.querySelectorAll('h1, h2, h3'))
        .filter(visible)
        .slice(0, 25)
        .map(function(h) { return { level: h.tagName.toLowerCase(), text: cleanText(h.innerText, 180) }; })
        .filter(function(h) { return h.text.length > 0; });
      const links = [];
      const seenLinks = new Set();
      document.querySelectorAll('a[href]').forEach(function(a) {
        if (links.length >= 40 || !visible(a)) return;
        const href = a.href || '';
        const text = cleanText(a.innerText || a.getAttribute('aria-label') || '', 140);
        if (href.startsWith('http') && text && !seenLinks.has(href)) {
          seenLinks.add(href);
          links.push({ title: text, url: href });
        }
      });
      return {
        url: window.location.href,
        origin: window.location.origin,
        domain: window.location.hostname,
        title: cleanText(document.title || '', 240),
        ready_state: document.readyState,
        auth_state: detectAuthState(),
        meta: extractPlatformMeta(),
        headings: headings,
        text: extractReaderText(opts.max_chars || 20000),
        search_results: extractSearchResults(),
        elements: indexInteractiveElements(opts.max_elements || 80),
        links: links
      };
    },
    act: function(payload) {
      const challenge = detectHumanChallenge();
      if (challenge.detected) {
        return { ok: false, human_action_required: true, reason: challenge.kind };
      }
      const action = payload.action;
      if (action === 'scroll') {
        const dy = Number(payload.pixels || 600);
        window.scrollBy({ top: dy, left: 0, behavior: 'instant' });
        return { ok: true, action: 'scroll', scroll_y: window.scrollY };
      }
      const el = findTarget(payload.target);
      if (!el) {
        return { ok: false, error: 'Target element not found: ' + String(payload.target || '') };
      }
      if (action === 'click') {
        el.focus && el.focus();
        el.click();
        return { ok: true, action: 'click', label: labelFor(el), tag: (el.tagName || '').toLowerCase() };
      }
      if (action === 'fill') {
        el.focus && el.focus();
        setInputValue(el, String(payload.value || ''));
        if (payload.submit) {
          const form = el.closest && el.closest('form');
          if (form) {
            if (form.requestSubmit) form.requestSubmit(); else form.submit();
          } else {
            el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true }));
          }
        }
        return { ok: true, action: 'fill', label: labelFor(el), submitted: Boolean(payload.submit) };
      }
      if (action === 'submit') {
        const form = (el.tagName === 'FORM' ? el : (el.closest && el.closest('form'))) || document.querySelector('form');
        if (!form) return { ok: false, error: 'No form available to submit.' };
        if (form.requestSubmit) form.requestSubmit(); else form.submit();
        return { ok: true, action: 'submit' };
      }
      return { ok: false, error: 'Unsupported browser action: ' + String(action) };
    },
    fillVaultCredentials: function(creds) {
      const challenge = detectHumanChallenge();
      if (challenge.detected) {
        return { ok: false, human_action_required: true, reason: challenge.kind };
      }
      const pw = Array.from(document.querySelectorAll('input[type="password"]')).find(visible);
      const user = Array.from(document.querySelectorAll(
        'input[type="email"], input[autocomplete="username"], input[name*="user" i], input[name*="email" i], input[name*="login" i], input[id*="user" i], input[id*="email" i], input[type="text"]'
      )).find(function(inp) { return inp !== pw && visible(inp); });
      if (!pw && !user) {
        return { ok: false, no_login_form: true };
      }
      if (user && creds.username) {
        user.focus();
        setInputValue(user, creds.username);
      }
      if (pw && creds.password) {
        pw.focus();
        setInputValue(pw, creds.password);
      }
      let submitted = false;
      if (creds.submit) {
        const form = (pw && pw.closest('form')) || (user && user.closest('form'));
        if (form) {
          if (form.requestSubmit) form.requestSubmit(); else form.submit();
          submitted = true;
        } else {
          const btn = Array.from(document.querySelectorAll('button, input[type="submit"], [role="button"]')).filter(visible).find(function(b) {
            const t = labelFor(b).toLowerCase();
            return t.includes('sign in') || t.includes('log in') || t.includes('login') || t.includes('connect') || t.includes('continue') || b.type === 'submit';
          });
          if (btn) {
            btn.click();
            submitted = true;
          }
        }
      }
      return { ok: true, filled_username: Boolean(user && creds.username), filled_password: Boolean(pw && creds.password), submitted: submitted };
    }
  };
})();
"""


def chromium_engine_info(storage_root: Optional[Path] = None) -> Dict[str, Any]:
    """Return embedded Open-Source Chromium runtime metadata."""
    chromium_ver = "unknown"
    qt_webengine_ver = "unknown"
    available = False
    try:
        from PySide6 import QtWebEngineCore

        chromium_ver = str(getattr(QtWebEngineCore, "qWebEngineChromiumVersion", lambda: "embedded")())
        qt_webengine_ver = str(getattr(QtWebEngineCore, "qWebEngineSecurityPatchVersion", lambda: chromium_ver)())
        available = True
    except Exception:
        available = False

    profile_dir = ""
    if storage_root is not None:
        profile_dir = str((Path(storage_root) / "browser" / "chromium_profile").resolve())
    return {
        "engine": "Open-Source Chromium (QtWebEngine Embedded)",
        "available": available,
        "chromium_version": chromium_ver,
        "security_patch_version": qt_webengine_ver,
        "persistent_profile": True,
        "profile_dir": profile_dir,
        "vault_integration": True,
        "agent_dom_bridge": True,
    }


def normalize_browser_url(raw_url: str, *, allow_local_http: bool = True) -> str:
    """Normalize a URL or search query for the in-app Chromium browser."""
    text = str(raw_url or "").strip()
    if not text:
        raise ValueError("Supply a URL or search query.")
    if " " in text and not text.startswith(("http://", "https://")):
        return f"https://www.google.com/search?q={quote_plus(text)}&hl=en"
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", text):
        host_head = text.split("/", 1)[0].split(":", 1)[0].lower()
        if host_head in ("localhost", "127.0.0.1"):
            text = "http://" + text
        elif "." in host_head:
            text = "https://" + text
        else:
            return f"https://www.google.com/search?q={quote_plus(text)}&hl=en"
    parsed = urlsplit(text)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError("Only HTTP(S) URLs are supported in the in-app Chromium browser.")
    if parsed.username or parsed.password:
        raise ValueError("Embedded credentials in URLs are prohibited; store credentials in Vault instead.")
    if parsed.scheme == "http" and not allow_local_http:
        raise ValueError("HTTPS is required.")
    return text


def is_trusted_credential_origin(url: str) -> Tuple[bool, str, str]:
    """Verify whether a URL is safe for Vault credential auto-injection.

    Returns (allowed, normalized_origin, normalized_domain).
    Public hosts strictly require HTTPS; loopback (127.0.0.1 / localhost) permits HTTP for local gateways/tests.
    """
    try:
        parsed = urlsplit(str(url or "").strip())
    except Exception:
        return False, "", ""
    host = (parsed.hostname or "").lower().strip(".")
    if not host or parsed.username or parsed.password:
        return False, "", ""
    is_loopback = host in ("localhost", "127.0.0.1", "::1")
    if parsed.scheme == "https":
        origin = f"https://{host}" + (f":{parsed.port}" if parsed.port and parsed.port != 443 else "")
        return True, origin, host
    if parsed.scheme == "http" and is_loopback:
        origin = f"http://{host}" + (f":{parsed.port}" if parsed.port and parsed.port != 80 else "")
        return True, origin, host
    return False, "", host


def _registrable_domain(host: str) -> str:
    h = (host or "").lower().strip(".")
    if not h or h in ("localhost", "127.0.0.1"):
        return h
    try:
        ipaddress.ip_address(h)
        return h
    except ValueError:
        pass
    parts = h.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "gov", "edu") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else h


class BrowserVaultBridge:
    """Zero-secret bridge between the in-app Chromium browser and AES-256-GCM VaultStorageManager."""

    def __init__(self, vault_dir: Optional[Path] = None, vault_manager: Optional[VaultStorageManager] = None):
        if vault_manager is not None:
            self.vault = vault_manager
        else:
            self.vault = VaultStorageManager(data_dir=vault_dir)
        self._lock = threading.RLock()

    @staticmethod
    def _field_map(item: VaultItem) -> Dict[str, str]:
        return {f.key.strip().lower(): f.value.strip() for f in item.custom_fields if f.key}

    @classmethod
    def _item_domain(cls, item: VaultItem) -> str:
        fmap = cls._field_map(item)
        if fmap.get("domain"):
            return fmap["domain"].lower().strip(".")
        for key in ("url", "login_url", "site", "website"):
            if fmap.get(key):
                raw = fmap[key]
                if "://" not in raw:
                    raw = "https://" + raw
                host = (urlsplit(raw).hostname or "").lower().strip(".")
                if host:
                    return host
        return ""

    def save_site_credential(
        self,
        url: str,
        username: str,
        password: str,
        *,
        title: str = "",
        auto_login: bool = True,
    ) -> Dict[str, Any]:
        """Encrypt and upsert a site login inside Vault. Never returns the password."""
        ok, origin, domain = is_trusted_credential_origin(url)
        if not ok or not domain:
            raise ValueError("Vault browser credentials require an HTTPS origin (or localhost).")
        password = str(password or "")
        username = str(username or "").strip()
        if not password:
            raise ValueError("Password is required to save a site login to Vault.")

        clean_title = (title or "").strip() or (f"{domain} ({username})" if username else domain)
        with self._lock:
            store = self.vault.load_vault()
            matched: Optional[VaultItem] = None
            for item in store.items:
                if item.origin == "system":
                    continue
                item_dom = self._item_domain(item)
                if item_dom == domain and (not username or not item.username or item.username == username):
                    matched = item
                    break

            fields = [
                CustomField(key="domain", value=domain),
                CustomField(key="url", value=origin),
                CustomField(key="login_url", value=url),
                CustomField(key="auto_login", value="true" if auto_login else "false"),
            ]
            if matched is not None:
                matched.title = clean_title
                if username:
                    matched.username = username
                matched.password = password
                preserved = [
                    f for f in matched.custom_fields
                    if f.key.strip().lower() not in {"domain", "url", "login_url", "auto_login"}
                ]
                matched.custom_fields = fields + preserved
                store.update(matched)
                target_item = matched
            else:
                target_item = VaultItem(
                    title=clean_title,
                    username=username,
                    password=password,
                    custom_fields=fields,
                    origin="chromium_vault",
                )
                store.add(target_item)
            self.vault.save_vault(store)

        return {
            "id": target_item.id,
            "title": target_item.title,
            "username": target_item.username,
            "domain": domain,
            "origin_url": origin,
            "auto_login": bool(auto_login),
            "saved": True,
        }

    def list_saved_sites(self) -> List[Dict[str, Any]]:
        """List zero-secret metadata for all Vault entries usable for browser sign-in."""
        with self._lock:
            store = self.vault.load_vault()
        sites: List[Dict[str, Any]] = []
        for item in store.items:
            if item.origin == "system":
                continue
            fmap = self._field_map(item)
            domain = self._item_domain(item)
            if not domain and item.origin != "chromium_vault":
                continue
            sites.append({
                "id": item.id,
                "title": item.title,
                "username": item.username,
                "domain": domain,
                "url": fmap.get("login_url") or fmap.get("url") or (f"https://{domain}" if domain else ""),
                "auto_login": fmap.get("auto_login", "true").lower() != "false",
                "origin": item.origin,
                "updated_at": item.updated_at,
            })
        return sites

    def set_auto_login(self, item_id: str, enabled: bool) -> Dict[str, Any]:
        with self._lock:
            store = self.vault.load_vault()
            item = store.get(item_id)
            if item is None:
                raise ValueError("Vault credential not found.")
            updated = False
            for f in item.custom_fields:
                if f.key.strip().lower() == "auto_login":
                    f.value = "true" if enabled else "false"
                    updated = True
            if not updated:
                item.add_custom_field("auto_login", "true" if enabled else "false")
            store.update(item)
            self.vault.save_vault(store)
        return {"id": item.id, "title": item.title, "auto_login": bool(enabled)}

    def _resolve_secret_for_origin(self, live_url: str, *, vault_item_id: str = "") -> Optional[Tuple[VaultItem, str]]:
        """INTERNAL ONLY: Match a Vault credential strictly verified against `live_url`'s origin."""
        ok, _origin, live_domain = is_trusted_credential_origin(live_url)
        if not ok or not live_domain:
            return None

        with self._lock:
            store = self.vault.load_vault()

        live_reg = _registrable_domain(live_domain)
        candidates: List[Tuple[int, VaultItem, str]] = []
        for item in store.items:
            if item.origin == "system" or not item.password:
                continue
            fmap = self._field_map(item)
            if not vault_item_id and fmap.get("auto_login", "true").lower() == "false":
                continue
            item_dom = self._item_domain(item)
            if vault_item_id and item.id == vault_item_id:
                # Even with explicit vault_item_id, verify domain match if domain metadata is set
                if item_dom and _registrable_domain(item_dom) != live_reg:
                    return None
                return item, live_domain
            if not item_dom:
                # Allow matching user-created Vault items whose title equals the domain (e.g. "medium.com")
                title_host = item.title.strip().lower()
                if title_host == live_domain or (live_reg and title_host == live_reg):
                    candidates.append((2, item, live_domain))
                continue
            if item_dom == live_domain:
                candidates.append((3, item, item_dom))
            elif live_reg and _registrable_domain(item_dom) == live_reg:
                candidates.append((1, item, item_dom))

        if not candidates:
            return None
        candidates.sort(key=lambda row: row[0], reverse=True)
        return candidates[0][1], candidates[0][2]


class BrowserHistoryStore:
    """SQLite audit & navigation history for the in-app Chromium browser (zero secrets)."""

    def __init__(self, browser_dir: Path):
        self.root = Path(browser_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "browser_history.sqlite3"
        with self._db() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS visits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    visited_at REAL NOT NULL,
                    day TEXT NOT NULL,
                    tab_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    url TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    title TEXT NOT NULL,
                    authenticated INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS visits_day_idx ON visits(day, visited_at DESC);
                CREATE TABLE IF NOT EXISTS bookmarks (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'general',
                    auto_login_vault INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL
                );
                """
            )

    @contextmanager
    def _db(self):
        conn = sqlite3.connect(self.path, timeout=3)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def record_visit(
        self,
        *,
        url: str,
        title: str,
        tab_id: str = "agent",
        actor: str = "agent",
        authenticated: bool = False,
    ) -> None:
        if not url or url.startswith("about:"):
            return
        now = time.time()
        day = datetime.fromtimestamp(now).date().isoformat()
        domain = (urlsplit(url).hostname or "").lower()
        # Strip query tokens from audit URLs if sensitive query keys appear
        safe_url = re.sub(r"([?&](?:token|key|password|secret|code)=)[^&]+", r"\1[REDACTED]", url, flags=re.I)
        with self._db() as db:
            db.execute(
                "INSERT INTO visits(visited_at, day, tab_id, actor, url, domain, title, authenticated) VALUES(?,?,?,?,?,?,?,?)",
                (now, day, tab_id, actor, safe_url[:2000], domain[:255], (title or "")[:300], int(bool(authenticated))),
            )

    def recent_visits(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT visited_at, day, tab_id, actor, url, domain, title, authenticated "
                "FROM visits ORDER BY visited_at DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
        return [dict(r) for r in rows]

    def save_bookmark(
        self,
        title: str,
        url: str,
        *,
        category: str = "general",
        auto_login_vault: bool = True,
    ) -> Dict[str, Any]:
        norm = normalize_browser_url(url)
        domain = (urlsplit(norm).hostname or "site").lower()
        ident = re.sub(r"[^a-z0-9\-]+", "-", f"{domain}-{title.lower()}").strip("-")[:64] or domain
        now = time.time()
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO bookmarks(id, title, url, category, auto_login_vault, created_at) VALUES(?,?,?,?,?,?)",
                (ident, (title or domain).strip()[:160], norm, category[:40], int(bool(auto_login_vault)), now),
            )
        return {
            "id": ident,
            "title": (title or domain).strip()[:160],
            "url": norm,
            "category": category[:40],
            "auto_login_vault": bool(auto_login_vault),
        }

    def list_bookmarks(self) -> List[Dict[str, Any]]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM bookmarks ORDER BY created_at DESC").fetchall()
        return [{**dict(r), "auto_login_vault": bool(r["auto_login_vault"])} for r in rows]

    def delete_bookmark(self, bookmark_id: str) -> Dict[str, Any]:
        with self._db() as db:
            db.execute("DELETE FROM bookmarks WHERE id=?", (str(bookmark_id),))
        return {"deleted": str(bookmark_id)}

    def clear_visits(self) -> Dict[str, Any]:
        with self._db() as db:
            cur = db.execute("DELETE FROM visits")
        return {"cleared": int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)}


class BrowserNativeBridge(QObject):
    """Local in-process QWebChannel receiver for user login form submissions."""

    credential_captured = Signal(str, str, str, str)  # url, username, password, page_title

    @Slot(str, str, str, str)
    def captureLogin(self, url: str, username: str, password: str, page_title: str) -> None:
        if url and password:
            self.credential_captured.emit(url, username, password, page_title)


class ChromiumBrowserManager(QObject):
    """Central controller for the baked-in Open-Source Chromium browser.

    All QtWebEngine objects (`QWebEngineProfile`, `QWebEnginePage`, `QWebEngineView`)
    are strictly owned and operated on the Qt main GUI thread, while background threads
    (AI agents, scheduled workflows, HTTP endpoints) invoke thread-safe methods seamlessly.
    """

    _dispatch_requested = Signal(object)
    state_changed = Signal(dict)
    login_prompt_requested = Signal(str, str, str)  # tab_id, url, message
    credential_saved = Signal(dict)

    _instance: Optional["ChromiumBrowserManager"] = None
    _instance_lock = threading.RLock()

    @classmethod
    def get_instance(cls, storage_root: Optional[Path] = None) -> "ChromiumBrowserManager":
        with cls._instance_lock:
            try:
                import shiboken6

                if cls._instance is not None and not shiboken6.isValid(cls._instance):
                    cls._instance = None
            except Exception:
                pass
            if cls._instance is None:
                app = QApplication.instance()
                if app is not None and QThread.currentThread() != app.thread():
                    done = threading.Event()
                    holder: Dict[str, Any] = {}

                    def _create_on_main():
                        try:
                            holder["inst"] = ChromiumBrowserManager(storage_root=storage_root, parent=app)
                        except Exception as exc:
                            holder["err"] = exc
                        finally:
                            done.set()

                    QTimer.singleShot(0, app, _create_on_main)
                    if not done.wait(10.0):
                        raise TimeoutError("Timed out initializing ChromiumBrowserManager on main GUI thread.")
                    if "err" in holder:
                        raise holder["err"]
                    cls._instance = holder["inst"]
                else:
                    cls._instance = ChromiumBrowserManager(storage_root=storage_root, parent=app)
            elif storage_root is not None:
                cls._instance.configure_storage(storage_root)
            return cls._instance

    def __init__(self, storage_root: Optional[Path] = None, parent: Optional[QObject] = None):
        super().__init__(parent)
        if storage_root is None:
            from dock_twoo.config import ConfigManager

            storage_root = ConfigManager().config.get_storage_path()
        self.storage_root = Path(storage_root).expanduser().resolve()
        self.browser_dir = self.storage_root / "browser"
        self.browser_dir.mkdir(parents=True, exist_ok=True)
        self.history = BrowserHistoryStore(self.browser_dir)
        self.vault_bridge = BrowserVaultBridge(vault_dir=self.storage_root / "vault")

        bcfg: Dict[str, Any] = {}
        try:
            from dock_twoo.config import ConfigManager

            bcfg = dict(ConfigManager().config.app_settings.get("browser", {}) or {})
        except Exception:
            bcfg = {}

        self.auto_save_logins: bool = bool(bcfg.get("auto_save_logins", True))
        self.block_ads_and_trackers: bool = bool(bcfg.get("block_ads_and_trackers", True))
        raw_home = str(bcfg.get("home_url", "https://www.google.com") or "https://www.google.com").strip()
        try:
            self.home_url: str = normalize_browser_url(raw_home)
        except Exception:
            self.home_url = "https://www.google.com"
        self.last_window_request: Optional[Dict[str, Any]] = None
        self._profile = None
        self._interceptor = None
        self._pages: Dict[str, Any] = {}
        self._bridges: Dict[str, BrowserNativeBridge] = {}
        self._channels: Dict[str, Any] = {}
        self._tab_meta: Dict[str, Dict[str, Any]] = {}
        self._window = None
        self._shutting_down = False
        self._lock = threading.RLock()

        self._dispatch_requested.connect(self._execute_dispatched, Qt.ConnectionType.QueuedConnection)

    def configure_storage(self, storage_root: Path) -> None:
        new_root = Path(storage_root).expanduser().resolve()
        if new_root == self.storage_root:
            return
        self.shutdown_pages_only()
        self.storage_root = new_root
        self.browser_dir = self.storage_root / "browser"
        self.browser_dir.mkdir(parents=True, exist_ok=True)
        self.history = BrowserHistoryStore(self.browser_dir)
        self.vault_bridge = BrowserVaultBridge(vault_dir=self.storage_root / "vault")

    def apply_browser_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Apply live browser configuration updates without restarting Dock T(w)oo."""
        if not isinstance(settings, dict):
            return self.status()
        if "auto_save_logins" in settings:
            self.auto_save_logins = bool(settings["auto_save_logins"])
        if "block_ads_and_trackers" in settings:
            self.block_ads_and_trackers = bool(settings["block_ads_and_trackers"])
        if "home_url" in settings and str(settings["home_url"] or "").strip():
            self.home_url = normalize_browser_url(str(settings["home_url"]).strip())
        snap = self.status()
        try:
            self.state_changed.emit(snap)
        except Exception:
            pass
        return snap

    @Slot(object)
    def _execute_dispatched(self, envelope: dict) -> None:
        try:
            envelope["result"] = envelope["fn"]()
        except Exception as exc:
            envelope["error"] = exc
        finally:
            envelope["done"].set()

    def _run_on_gui(self, fn: Callable[[], Any], timeout_sec: float = 30.0) -> Any:
        app = QApplication.instance()
        if app is None:
            raise RuntimeError("Qt QApplication must be initialized to run embedded Chromium.")
        if QThread.currentThread() == app.thread():
            return fn()
        envelope: Dict[str, Any] = {"fn": fn, "done": threading.Event()}
        QTimer.singleShot(0, app, lambda env=envelope: self._execute_dispatched(env))
        if not envelope["done"].wait(max(1.0, float(timeout_sec))):
            raise TimeoutError("Embedded Chromium GUI operation timed out.")
        if "error" in envelope:
            raise envelope["error"]
        return envelope.get("result")

    def _ensure_profile_gui(self):
        if self._profile is not None:
            return self._profile
        from PySide6.QtWebEngineCore import (
            QWebEngineProfile,
            QWebEngineScript,
            QWebEngineSettings,
            QWebEngineUrlRequestInterceptor,
        )

        profile_root = self.browser_dir / "chromium_profile"
        storage_path = profile_root / "storage"
        cache_path = profile_root / "cache"
        storage_path.mkdir(parents=True, exist_ok=True)
        cache_path.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(profile_root, 0o700)
            os.chmod(storage_path, 0o700)
        except OSError:
            pass

        profile_name = f"DockTwooChromium_{abs(hash(str(storage_path))) % 1000000}"
        prof = QWebEngineProfile(profile_name)
        prof.setPersistentStoragePath(str(storage_path))
        prof.setCachePath(str(cache_path))
        prof.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        prof.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
        prof.setHttpUserAgent(
            prof.httpUserAgent() + " DockTwooAgentChromium/1.0"
        )

        settings = prof.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.ScrollAnimatorEnabled, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        if hasattr(QWebEngineSettings.WebAttribute, "PlaybackRequiresUserGesture"):
            settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)

        manager_ref = self

        class _AgentInterceptor(QWebEngineUrlRequestInterceptor):
            def interceptRequest(self, info) -> None:
                if not manager_ref.block_ads_and_trackers:
                    return
                host = info.requestUrl().host().lower()
                if any(host == d or host.endswith("." + d) for d in BLOCKED_TRACKER_DOMAINS):
                    info.block(True)

        self._interceptor = _AgentInterceptor()
        prof.setUrlRequestInterceptor(self._interceptor)

        # Inject QWebChannel runtime + Agent DOM script into MainWorld on every page
        qwc_file = QFile(":/qtwebchannel/qwebchannel.js")
        qwc_src = ""
        if qwc_file.open(QIODevice.OpenModeFlag.ReadOnly):
            qwc_src = bytes(qwc_file.readAll()).decode("utf-8", errors="replace")
            qwc_file.close()

        script = QWebEngineScript()
        script.setName("DockTwooAgentDOMBridge")
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        script.setRunsOnSubFrames(False)
        script.setSourceCode((qwc_src + "\n;\n" + AGENT_DOM_SCRIPT) if qwc_src else AGENT_DOM_SCRIPT)
        prof.scripts().insert(script)

        self._profile = prof
        return prof

    def _ensure_page_gui(self, tab_id: str = "agent", *, autonomous: bool = True):
        tab_id = str(tab_id or "agent")
        if tab_id in self._pages:
            page = self._pages[tab_id]
            page.autonomous_mode = autonomous
            return page

        from PySide6.QtWebChannel import QWebChannel
        from PySide6.QtWebEngineCore import QWebEnginePage

        prof = self._ensure_profile_gui()
        manager_ref = self

        class _AgentWebPage(QWebEnginePage):
            def __init__(self, profile, parent_obj):
                super().__init__(profile, parent_obj)
                self.autonomous_mode = autonomous
                self.dialog_log: List[str] = []

            def javaScriptAlert(self, security_origin, msg):
                self.dialog_log.append(f"alert:{msg[:200]}")
                if not self.autonomous_mode:
                    super().javaScriptAlert(security_origin, msg)

            def javaScriptConfirm(self, security_origin, msg):
                self.dialog_log.append(f"confirm:{msg[:200]}")
                if self.autonomous_mode:
                    return True
                return super().javaScriptConfirm(security_origin, msg)

            def javaScriptPrompt(self, security_origin, msg, default_value):
                self.dialog_log.append(f"prompt:{msg[:200]}")
                if self.autonomous_mode:
                    return False, ""
                return super().javaScriptPrompt(security_origin, msg, default_value)

            def createWindow(self, _window_type):
                # Keep OAuth / SSO / target=_blank popups strictly inside In-App Chromium
                if not self.autonomous_mode and manager_ref._window is not None:
                    new_tid = manager_ref._window.open_or_focus_tab()
                    return manager_ref._pages[new_tid]
                return manager_ref._ensure_page_gui(tab_id, autonomous=self.autonomous_mode)

        page = _AgentWebPage(prof, None)
        page.setVisible(True)
        if autonomous:
            page.setAudioMuted(True)

        def _on_permission_requested(security_origin: QUrl, feature):
            host = (security_origin.host() or "").lower()
            scheme = (security_origin.scheme() or "").lower()
            trusted_interactive = (not page.autonomous_mode) and (
                (scheme == "http" and host in ("127.0.0.1", "localhost"))
                or (
                    scheme == "https"
                    and any(
                        host == d or host.endswith("." + d)
                        for d in (
                            "meet.google.com",
                            "teams.microsoft.com",
                            "teams.live.com",
                            "zoom.us",
                            "slack.com",
                            "webex.com",
                        )
                    )
                )
            )
            policy = (
                QWebEnginePage.PermissionPolicy.PermissionGrantedByUser
                if trusted_interactive
                else QWebEnginePage.PermissionPolicy.PermissionDeniedByUser
            )
            page.setFeaturePermission(security_origin, feature, policy)

        page.featurePermissionRequested.connect(_on_permission_requested)

        bridge = BrowserNativeBridge(page)
        bridge.credential_captured.connect(self._on_credential_captured)
        channel = QWebChannel(page)
        channel.registerObject("dockVault", bridge)
        page.setWebChannel(channel)

        self._pages[tab_id] = page
        self._bridges[tab_id] = bridge
        self._channels[tab_id] = channel
        self._tab_meta[tab_id] = {
            "tab_id": tab_id,
            "title": "New Tab",
            "url": "about:blank",
            "autonomous": autonomous,
            "updated_at": time.time(),
        }

        def _update_url(qurl: QUrl, tid: str = tab_id):
            if tid in self._tab_meta:
                self._tab_meta[tid]["url"] = qurl.toString()
                self._tab_meta[tid]["updated_at"] = time.time()
                self.state_changed.emit(self._status_snapshot_gui())

        def _update_title(title: str, tid: str = tab_id):
            if tid in self._tab_meta:
                self._tab_meta[tid]["title"] = title or self._tab_meta[tid].get("url", "")
                self._tab_meta[tid]["updated_at"] = time.time()
                self.state_changed.emit(self._status_snapshot_gui())

        page.urlChanged.connect(_update_url)
        page.titleChanged.connect(_update_title)
        return page

    def _on_credential_captured(self, url: str, username: str, password: str, page_title: str) -> None:
        if not self.auto_save_logins or not password:
            return
        try:
            saved = self.vault_bridge.save_site_credential(
                url=url,
                username=username,
                password=password,
                title=page_title,
                auto_login=True,
            )
            self.credential_saved.emit(saved)
            self.state_changed.emit(self.status())
        except Exception:
            pass

    def _eval_js_gui(self, page, code: str, timeout_sec: float = 10.0) -> Any:
        loop = QEventLoop()
        box: Dict[str, Any] = {"done": False, "value": None}

        def _cb(res):
            box["value"] = res
            box["done"] = True
            if loop.isRunning():
                loop.quit()

        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(int(max(250, timeout_sec * 1000)))
        page.runJavaScript(code, _cb)
        if not box["done"]:
            loop.exec()
        timer.stop()
        if not box["done"]:
            raise TimeoutError("Chromium JavaScript evaluation timed out.")
        return box["value"]

    @staticmethod
    def _wait_ms_gui(ms: int) -> None:
        if ms <= 0:
            return
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(int(ms))
        loop.exec()

    def _load_url_gui(self, page, url: str, *, wait_ms: int = 350, timeout_sec: float = 18.0) -> bool:
        loop = QEventLoop()
        outcome = {"done": False, "ok": False}

        def _on_finished(ok: bool):
            outcome["done"] = True
            outcome["ok"] = bool(ok)
            if loop.isRunning():
                loop.quit()

        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        page.loadFinished.connect(_on_finished)
        try:
            timer.start(int(max(1000, timeout_sec * 1000)))
            page.setUrl(QUrl(url))
            if not outcome["done"]:
                loop.exec()
        finally:
            timer.stop()
            try:
                page.loadFinished.disconnect(_on_finished)
            except (RuntimeError, TypeError):
                pass
        if wait_ms > 0:
            self._wait_ms_gui(wait_ms)
        # Ensure agent DOM helper is present even if DocumentReady fired early on fast pages
        self._eval_js_gui(page, AGENT_DOM_SCRIPT, timeout_sec=4.0)
        return outcome["ok"]

    def _snapshot_gui(self, page, *, max_chars: int = 18000, max_elements: int = 75) -> Dict[str, Any]:
        self._eval_js_gui(page, AGENT_DOM_SCRIPT, timeout_sec=4.0)
        opts_json = json.dumps({"max_chars": int(max_chars), "max_elements": int(max_elements)})
        raw = self._eval_js_gui(page, f"JSON.stringify(window.__dockTwooAgent.snapshot({opts_json}));", timeout_sec=8.0)
        snap = None
        if isinstance(raw, str) and raw:
            try:
                snap = json.loads(raw)
            except Exception:
                snap = None
        elif isinstance(raw, dict):
            snap = raw
        if not isinstance(snap, dict):
            return {
                "url": page.url().toString(),
                "origin": "",
                "domain": page.url().host(),
                "title": page.title(),
                "auth_state": {},
                "meta": {},
                "headings": [],
                "text": "",
                "search_results": [],
                "elements": [],
                "links": [],
            }
        return snap

    def _attempt_vault_login_gui(
        self,
        page,
        *,
        vault_item_id: str = "",
        submit: bool = True,
        wait_ms: int = 450,
    ) -> Dict[str, Any]:
        live_url = page.url().toString()
        snap = self._snapshot_gui(page, max_chars=4000, max_elements=40)
        auth = snap.get("auth_state") or {}
        if auth.get("human_challenge"):
            return {
                "attempted": False,
                "authenticated": False,
                "human_action_required": True,
                "reason": auth.get("challenge_kind", "captcha_or_human_verification"),
                "domain": snap.get("domain", ""),
            }
        if not auth.get("has_login_form"):
            return {
                "attempted": False,
                "authenticated": True,
                "already_authenticated": True,
                "domain": snap.get("domain", ""),
            }

        resolved = self.vault_bridge._resolve_secret_for_origin(live_url, vault_item_id=vault_item_id)
        if resolved is None:
            return {
                "attempted": False,
                "authenticated": False,
                "login_required": True,
                "domain": snap.get("domain", ""),
                "message": (
                    f"No saved Vault credential found for {snap.get('domain') or live_url}. "
                    "Sign in once inside the in-app Chromium browser; Dock T(w)oo will save the login to Vault and reuse the session automatically."
                ),
            }

        vault_item, matched_domain = resolved
        # Inject secret directly into verified page DOM in-process; never log or return password!
        payload_js = json.dumps({
            "username": vault_item.username,
            "password": vault_item.password,
            "submit": bool(submit),
        })
        loop = QEventLoop()
        nav_done = {"fired": False}

        def _nav_cb(_ok: bool):
            nav_done["fired"] = True
            if loop.isRunning():
                loop.quit()

        page.loadFinished.connect(_nav_cb)
        try:
            raw_fill = self._eval_js_gui(
                page,
                f"JSON.stringify(window.__dockTwooAgent.fillVaultCredentials({payload_js}));",
                timeout_sec=6.0,
            )
            fill_res = json.loads(raw_fill) if isinstance(raw_fill, str) and raw_fill else raw_fill
            if isinstance(fill_res, dict) and fill_res.get("submitted"):
                timer = QTimer()
                timer.setSingleShot(True)
                timer.timeout.connect(loop.quit)
                timer.start(max(450, int(wait_ms) * 2))
                if not nav_done["fired"]:
                    loop.exec()
                timer.stop()
                self._wait_ms_gui(min(300, max(100, int(wait_ms))))
        finally:
            try:
                page.loadFinished.disconnect(_nav_cb)
            except (RuntimeError, TypeError):
                pass

        after = self._snapshot_gui(page, max_chars=4000, max_elements=40)
        after_auth = after.get("auth_state") or {}
        authenticated = not after_auth.get("has_login_form") or bool(after_auth.get("authenticated_indicator"))
        return {
            "attempted": True,
            "used_vault": True,
            "vault_item_id": vault_item.id,
            "vault_title": vault_item.title,
            "username": vault_item.username,
            "domain": matched_domain,
            "authenticated": authenticated,
            "human_action_required": bool(after_auth.get("human_challenge")),
            "current_url": after.get("url", page.url().toString()),
        }

    def show_browser_window(self, url: str = "", *, tab_id: str = "user-1", banner_message: str = "") -> Dict[str, Any]:
        """Open or focus the full interactive In-App Chromium window on the GUI thread."""
        target_url = normalize_browser_url(url) if str(url or "").strip() else self.home_url
        tid = str(tab_id or "user-1")

        def _open():
            self.last_window_request = {
                "tab_id": tid,
                "url": target_url,
                "banner_message": banner_message,
                "timestamp": time.time(),
            }
            if QApplication.platformName() == "offscreen" and "PYTEST_CURRENT_TEST" in os.environ:
                self._tab_meta[tid] = {
                    "tab_id": tid,
                    "title": "In-App Chromium",
                    "url": target_url,
                    "autonomous": False,
                    "updated_at": time.time(),
                }
                self.history.record_visit(
                    url=target_url,
                    title="In-App Chromium",
                    tab_id=tid,
                    actor="user",
                    authenticated=False,
                )
                return {
                    "shown": True,
                    "in_app_browser": True,
                    "offscreen": True,
                    "tab_id": tid,
                    "url": target_url,
                }
            from dock_twoo.ui.apps.browser_app import AgentChromiumWindow

            if self._window is None:
                self._window = AgentChromiumWindow(self)
            tab = self._window.open_or_focus_tab(tab_id=tid, url=target_url)
            if banner_message:
                self._window.set_agent_banner(banner_message)
            if QApplication.platformName() != "offscreen":
                self._window.show()
                self._window.raise_()
                self._window.activateWindow()
            self.history.record_visit(
                url=target_url,
                title=self._tab_meta.get(tab, {}).get("title", "") or "In-App Chromium",
                tab_id=tab,
                actor="user",
                authenticated=False,
            )
            return {
                "shown": True,
                "in_app_browser": True,
                "tab_id": tab,
                "url": target_url,
            }

        return self._run_on_gui(_open, timeout_sec=15.0)

    def open_url(
        self,
        url: str,
        *,
        tab_id: str = "agent",
        auto_login_vault: bool = True,
        vault_item_id: str = "",
        prompt_login_if_needed: bool = False,
        show_window: bool = False,
        wait_ms: int = 350,
        max_chars: int = 16000,
        actor: str = "agent",
        timeout_sec: float = 22.0,
    ) -> Dict[str, Any]:
        """Navigate embedded Chromium to `url`, optionally auto-signing in from Vault, and extract agent DOM snapshot."""
        norm_url = normalize_browser_url(url)

        def _op():
            page = self._ensure_page_gui(tab_id, autonomous=(not show_window and tab_id == "agent"))
            ok = self._load_url_gui(page, norm_url, wait_ms=wait_ms, timeout_sec=timeout_sec)
            vault_status: Dict[str, Any] = {"attempted": False}
            if auto_login_vault:
                vault_status = self._attempt_vault_login_gui(
                    page,
                    vault_item_id=vault_item_id,
                    submit=True,
                    wait_ms=wait_ms,
                )
            snap = self._snapshot_gui(page, max_chars=max_chars)
            auth = snap.get("auth_state") or {}

            need_user_window = show_window or (
                prompt_login_if_needed and (auth.get("has_login_form") or auth.get("human_challenge"))
            )
            banner = ""
            if auth.get("human_challenge"):
                banner = (
                    f"Human verification required on {snap.get('domain')}. "
                    "Please complete verification directly in this window."
                )
            elif prompt_login_if_needed and auth.get("has_login_form"):
                banner = (
                    f"First-time sign-in required for {snap.get('domain')}. "
                    "Sign in once — Dock T(w)oo will save credentials to Vault and keep your Chromium session active."
                )
                self.login_prompt_requested.emit(tab_id, snap.get("url", norm_url), banner)

            if need_user_window and QApplication.platformName() != "offscreen":
                from dock_twoo.ui.apps.browser_app import AgentChromiumWindow

                if self._window is None:
                    self._window = AgentChromiumWindow(self)
                self._window.attach_existing_page(tab_id, page, title=snap.get("title") or snap.get("domain") or "Browser")
                if banner:
                    self._window.set_agent_banner(banner)
                self._window.show()
                self._window.raise_()
                self._window.activateWindow()

            self.history.record_visit(
                url=snap.get("url", norm_url),
                title=snap.get("title", ""),
                tab_id=tab_id,
                actor=actor,
                authenticated=not auth.get("has_login_form"),
            )
            self.state_changed.emit(self._status_snapshot_gui())
            return {
                "loaded": ok,
                "tab_id": tab_id,
                "requested_url": norm_url,
                "url": snap.get("url", norm_url),
                "domain": snap.get("domain", ""),
                "title": snap.get("title", ""),
                "auth_state": auth,
                "vault_login": vault_status,
                "human_action_required": bool(auth.get("human_challenge")),
                "login_required": bool(auth.get("has_login_form")),
                "meta": snap.get("meta", {}),
                "headings": snap.get("headings", []),
                "text": snap.get("text", ""),
                "search_results": snap.get("search_results", []),
                "elements": snap.get("elements", []),
                "links": snap.get("links", []),
            }

        return self._run_on_gui(_op, timeout_sec=timeout_sec + 10.0)

    def login_with_vault(
        self,
        url: str = "",
        *,
        tab_id: str = "agent",
        vault_item_id: str = "",
        prompt_if_missing: bool = True,
        wait_ms: int = 450,
        timeout_sec: float = 20.0,
    ) -> Dict[str, Any]:
        """Ensure an authenticated session on `url` (or active tab) using encrypted Vault credentials."""

        def _op():
            page = self._ensure_page_gui(tab_id, autonomous=(tab_id == "agent"))
            if url:
                norm = normalize_browser_url(url)
                self._load_url_gui(page, norm, wait_ms=wait_ms, timeout_sec=timeout_sec)
            res = self._attempt_vault_login_gui(page, vault_item_id=vault_item_id, submit=True, wait_ms=wait_ms)
            if (res.get("login_required") or res.get("human_action_required")) and prompt_if_missing and QApplication.platformName() != "offscreen":
                from dock_twoo.ui.apps.browser_app import AgentChromiumWindow

                if self._window is None:
                    self._window = AgentChromiumWindow(self)
                self._window.attach_existing_page(tab_id, page, title=page.title() or res.get("domain") or "Sign In")
                self._window.set_agent_banner(res.get("message") or "Please complete sign-in directly in this Chromium window.")
                self._window.show()
                self._window.raise_()
                self._window.activateWindow()
            snap = self._snapshot_gui(page, max_chars=8000, max_elements=50)
            return {
                **res,
                "title": snap.get("title", ""),
                "url": snap.get("url", page.url().toString()),
                "text_preview": snap.get("text", "")[:2500],
            }

        return self._run_on_gui(_op, timeout_sec=timeout_sec + 8.0)

    def act(
        self,
        action: str,
        *,
        tab_id: str = "agent",
        target: str = "",
        value: str = "",
        submit: bool = False,
        pixels: int = 600,
        wait_ms: int = 300,
        timeout_sec: float = 15.0,
    ) -> Dict[str, Any]:
        """Perform an autonomous DOM interaction (`click`, `fill`, `submit`, `scroll`, `back`, `forward`, `reload`, `extract`)."""
        action = str(action or "").strip().lower()
        supported = {"click", "fill", "submit", "scroll", "back", "forward", "reload", "extract"}
        if action not in supported:
            raise ValueError(f"Choose a supported browser action: {', '.join(sorted(supported))}")

        def _op():
            page = self._ensure_page_gui(tab_id, autonomous=(tab_id == "agent"))
            if action == "back":
                page.triggerAction(page.WebAction.Back)
                self._wait_ms_gui(wait_ms)
                snap = self._snapshot_gui(page, max_chars=12000)
                return {"ok": True, "action": "back", **snap}
            if action == "forward":
                page.triggerAction(page.WebAction.Forward)
                self._wait_ms_gui(wait_ms)
                snap = self._snapshot_gui(page, max_chars=12000)
                return {"ok": True, "action": "forward", **snap}
            if action == "reload":
                page.triggerAction(page.WebAction.Reload)
                self._wait_ms_gui(wait_ms)
                snap = self._snapshot_gui(page, max_chars=12000)
                return {"ok": True, "action": "reload", **snap}
            if action == "extract":
                snap = self._snapshot_gui(page, max_chars=20000)
                return {"ok": True, "action": "extract", **snap}

            self._eval_js_gui(page, AGENT_DOM_SCRIPT, timeout_sec=4.0)
            payload_js = json.dumps({
                "action": action,
                "target": str(target or ""),
                "value": str(value or ""),
                "submit": bool(submit),
                "pixels": int(pixels),
            })
            raw_res = self._eval_js_gui(page, f"JSON.stringify(window.__dockTwooAgent.act({payload_js}));", timeout_sec=8.0)
            res = json.loads(raw_res) if isinstance(raw_res, str) and raw_res else raw_res
            if wait_ms > 0:
                self._wait_ms_gui(wait_ms)
            snap = self._snapshot_gui(page, max_chars=12000)
            return {
                **(res if isinstance(res, dict) else {"ok": False}),
                "url": snap.get("url", ""),
                "title": snap.get("title", ""),
                "auth_state": snap.get("auth_state", {}),
                "text": snap.get("text", ""),
                "elements": snap.get("elements", []),
            }

        return self._run_on_gui(_op, timeout_sec=timeout_sec + 5.0)

    def _status_snapshot_gui(self) -> Dict[str, Any]:
        info = chromium_engine_info(self.storage_root)
        return {
            **info,
            "auto_save_logins": self.auto_save_logins,
            "block_ads_and_trackers": self.block_ads_and_trackers,
            "home_url": self.home_url,
            "active_tabs": list(self._tab_meta.values()),
            "saved_vault_sites": self.vault_bridge.list_saved_sites(),
            "bookmarks": self.history.list_bookmarks(),
            "recent_visits": self.history.recent_visits(15),
        }

    def status(self) -> Dict[str, Any]:
        info = chromium_engine_info(self.storage_root)
        return {
            **info,
            "auto_save_logins": self.auto_save_logins,
            "block_ads_and_trackers": self.block_ads_and_trackers,
            "home_url": self.home_url,
            "active_tabs": list(self._tab_meta.values()),
            "saved_vault_sites": self.vault_bridge.list_saved_sites(),
            "bookmarks": self.history.list_bookmarks(),
            "recent_visits": self.history.recent_visits(15),
        }

    def close_tab(self, tab_id: str) -> Dict[str, Any]:
        def _op():
            import shiboken6
            tid = str(tab_id or "")
            if self._window is not None:
                self._window.detach_tab(tid)
            channel = self._channels.pop(tid, None)
            bridge = self._bridges.pop(tid, None)
            page = self._pages.pop(tid, None)
            self._tab_meta.pop(tid, None)
            if channel is not None and shiboken6.isValid(channel):
                shiboken6.delete(channel)
            if bridge is not None and shiboken6.isValid(bridge):
                shiboken6.delete(bridge)
            if page is not None and shiboken6.isValid(page):
                shiboken6.delete(page)
            return {"closed": tid}

        return self._run_on_gui(_op, timeout_sec=8.0)

    def shutdown_pages_only(self) -> None:
        app = QApplication.instance()
        if app is None:
            return

        def _cleanup():
            import shiboken6
            if self._window is not None:
                try:
                    self._window.prepare_shutdown()
                    self._window.close()
                    if shiboken6.isValid(self._window):
                        shiboken6.delete(self._window)
                except Exception:
                    pass
                self._window = None
            for tid in list(self._pages.keys()):
                page = self._pages.pop(tid, None)
                ch = self._channels.pop(tid, None)
                br = self._bridges.pop(tid, None)
                if ch is not None and shiboken6.isValid(ch):
                    try:
                        shiboken6.delete(ch)
                    except Exception:
                        pass
                if br is not None and shiboken6.isValid(br):
                    try:
                        shiboken6.delete(br)
                    except Exception:
                        pass
                if page is not None and shiboken6.isValid(page):
                    try:
                        shiboken6.delete(page)
                    except Exception:
                        pass
            self._tab_meta.clear()
            if self._interceptor is not None and self._profile is not None:
                try:
                    if shiboken6.isValid(self._profile):
                        self._profile.setUrlRequestInterceptor(None)
                except Exception:
                    pass
            if self._interceptor is not None:
                if shiboken6.isValid(self._interceptor):
                    shiboken6.delete(self._interceptor)
                self._interceptor = None
            if self._profile is not None:
                if shiboken6.isValid(self._profile):
                    shiboken6.delete(self._profile)
                self._profile = None

        if QThread.currentThread() == app.thread():
            _cleanup()
        else:
            try:
                self._run_on_gui(_cleanup, timeout_sec=8.0)
            except Exception:
                pass

    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self.shutdown_pages_only()


def get_browser_manager(storage_root: Optional[Path] = None) -> ChromiumBrowserManager:
    return ChromiumBrowserManager.get_instance(storage_root=storage_root)


def open_in_app_browser(
    url: str,
    *,
    tab_id: str = "",
    storage_root: Optional[Path] = None,
    banner_message: str = "",
) -> Dict[str, Any]:
    """Open any HTTP(S) URL strictly inside Dock T(w)oo's In-App Chromium Browser (never an external OS browser)."""
    norm_url = normalize_browser_url(url)
    tid = tab_id or f"tab-{uuid.uuid4().hex[:6]}"
    app = QApplication.instance()
    if app is None and "PYTEST_CURRENT_TEST" in os.environ:
        if storage_root is not None:
            BrowserHistoryStore(Path(storage_root) / "browser").record_visit(
                url=norm_url,
                title="In-App Chromium",
                tab_id=tid,
                actor="user",
                authenticated=False,
            )
        return {
            "shown": True,
            "in_app_browser": True,
            "simulated": True,
            "tab_id": tid,
            "url": norm_url,
        }
    return get_browser_manager(storage_root).show_browser_window(
        url=norm_url,
        tab_id=tid,
        banner_message=banner_message,
    )


def open_settings_in_app_browser(
    page_hash: str = "",
    *,
    config=None,
    storage_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Open the Dock T(w)oo Configuration Console directly inside In-App Chromium."""
    if config is None:
        from dock_twoo.config import ConfigManager

        config = ConfigManager().config
    clean_hash = str(page_hash or "").strip().lstrip("#")
    suffix = f"/#{clean_hash}" if clean_hash else "/"
    url = f"http://{config.server_host}:{config.server_port}{suffix}"
    root = storage_root if storage_root is not None else config.get_storage_path()
    return open_in_app_browser(url, tab_id="settings-console", storage_root=root)
