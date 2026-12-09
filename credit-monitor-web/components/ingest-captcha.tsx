"use client";

import Script from "next/script";
import { useEffect, useRef, useState } from "react";

type Widget = {
  render: (element: HTMLElement, options: Record<string, unknown>) => string;
  remove: (id: string) => void;
};

export function IngestCaptcha({ siteKey, onToken }: { siteKey: string; onToken: (token: string) => void }) {
  const container = useRef<HTMLDivElement>(null);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const turnstile = (window as Window & { turnstile?: Widget }).turnstile;
    if (!ready || !container.current || !turnstile) return;
    const widget = turnstile.render(container.current, {
      sitekey: siteKey,
      action: "ingest",
      theme: "auto",
      size: "flexible",
      callback: (token: string) => { setFailed(false); onToken(token); },
      "expired-callback": () => onToken(""),
      "error-callback": () => { onToken(""); setFailed(true); },
    });
    return () => turnstile.remove(widget);
  }, [ready, siteKey, onToken]);

  return (
    <div className="ingest-verification">
      <Script src="https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit"
        strategy="afterInteractive" onReady={() => setReady(true)} onError={() => setFailed(true)} />
      <div ref={container} />
      {failed && <p role="alert">Human verification could not load. Reopen this form and try again.</p>}
    </div>
  );
}
