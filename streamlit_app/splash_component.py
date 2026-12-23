"""Opening Mukut splash shown once per InI.ai browser-tab session."""

import streamlit as st

SPLASH_COMPONENT_VERSION = 2

_SPLASH_COMPONENT = st.components.v2.component(
    "ini_opening_mukut_splash_v2",
    html='<div id="ini-opening-splash-root" aria-live="polite"></div>',
    css="""
    #ini-opening-splash-root {
      font-family: Aptos, "Segoe UI", system-ui, sans-serif;
    }
    .ini-opening-splash {
      position: fixed;
      inset: 0;
      width: 100%;
      height: 100%;
      max-width: none;
      max-height: none;
      margin: 0;
      padding: 0;
      border: 0;
      display: none;
      place-items: center;
      overflow: hidden;
      background:
        radial-gradient(circle at 50% 48%, rgba(245, 27, 63, .055), transparent 25%),
        #ffffff;
    }
    .ini-opening-splash[open] { display: grid; }
    .ini-opening-splash::backdrop { background: #fff; }
    .ini-opening-splash__stage {
      width: min(34vw, 148px);
      min-width: 92px;
      perspective: 920px;
      transform-style: preserve-3d;
    }
    .ini-opening-splash__mukut {
      display: block;
      width: 100%;
      height: auto;
      transform-origin: 50% 50%;
      backface-visibility: visible;
      filter: drop-shadow(0 13px 22px rgba(245, 27, 63, .13));
      animation: ini-opening-mukut-turn 2.35s cubic-bezier(.34,.08,.14,1) both;
      will-change: transform, filter;
    }
    @keyframes ini-opening-mukut-turn {
      0% {
        transform: rotateY(-90deg) scale(.90);
        filter: brightness(.88) drop-shadow(0 8px 16px rgba(245, 27, 63, .08));
      }
      18% { transform: rotateY(-42deg) scale(.98); }
      52% {
        transform: rotateY(210deg) scale(1.025);
        filter: brightness(.94) drop-shadow(0 15px 25px rgba(245, 27, 63, .16));
      }
      82% { transform: rotateY(372deg) scale(1.012); }
      100% {
        transform: rotateY(360deg) scale(1);
        filter: brightness(1) drop-shadow(0 10px 20px rgba(245, 27, 63, .11));
      }
    }
    @media (max-width: 640px) {
      .ini-opening-splash__stage { width: min(35vw, 122px); }
    }
    @media (prefers-reduced-motion: reduce) {
      .ini-opening-splash__mukut {
        animation: ini-opening-mukut-arrive 900ms ease-out both;
      }
      @keyframes ini-opening-mukut-arrive {
        from { opacity: 0; transform: scale(.96); }
        to { opacity: 1; transform: scale(1); }
      }
    }
    """,
    js="""
    export default function (component) {
      const { parentElement, data } = component;
      const root = parentElement.querySelector('#ini-opening-splash-root');
      if (!root) return;

      const completedKey = 'ini_opening_splash_seen_session';
      const startedKey = 'ini_opening_splash_started_session';

      if (sessionStorage.getItem(completedKey) === '1') {
        root.innerHTML = '';
        return;
      }

      const startedAt = Number(sessionStorage.getItem(startedKey)) || Date.now();
      sessionStorage.setItem(startedKey, String(startedAt));

      root.innerHTML = `<dialog class="ini-opening-splash" aria-label="InI.ai is opening"><div class="ini-opening-splash__stage"><img class="ini-opening-splash__mukut" alt="Mukut"></div></dialog>`;
      const overlay = root.querySelector('.ini-opening-splash');
      overlay.querySelector('img').src = data.icon_data;
      overlay.addEventListener('cancel', event => event.preventDefault());
      const openingAttribute = 'data-ini-opening-splash';
      const openingToken = crypto.randomUUID();
      document.documentElement.setAttribute(openingAttribute, openingToken);
      overlay.showModal();

      const closeSplash = () => {
        if (overlay.open) overlay.close();
        overlay.remove();
        if (document.documentElement.getAttribute(openingAttribute) === openingToken) {
          document.documentElement.removeAttribute(openingAttribute);
        }
      };

      const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      const visibleFor = reducedMotion ? 1200 : 2850;
      const elapsed = Math.max(0, Date.now() - startedAt);
      const finishTimer = window.setTimeout(() => {
        sessionStorage.setItem(completedKey, '1');
        sessionStorage.removeItem(startedKey);
        closeSplash();
      }, Math.max(0, visibleFor - elapsed));

      return () => {
        window.clearTimeout(finishTimer);
        closeSplash();
      };
    }
    """,
)


def render_app_splash(
    *,
    icon_data: str,
    key: str = "ini_app_splash",
) -> None:
    """Render the splash once for the lifetime of the browser-tab session."""
    _SPLASH_COMPONENT(
        key=key,
        data={"icon_data": icon_data},
    )
