import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import api from "./api/client";
import App from "./App";
import Login from "./components/Auth/Login";
import SharedTrip from "./components/Shared/SharedTrip";
import type { SessionInfo } from "./types";

type AuthState = "loading" | "anonymous" | "admin";

export default function Root() {
  // Public, no-account share route: /s/<token>
  const path = window.location.pathname;
  const shareToken = path.startsWith("/s/") ? decodeURIComponent(path.slice(3)) : null;

  const [auth, setAuth] = useState<AuthState>("loading");

  const checkSession = useCallback(async () => {
    try {
      const { data } = await api.get<SessionInfo>("/api/auth/session", {
        headers: { "x-mn-skip-auth-redirect": "1" },
      });
      setAuth(data.role === "admin" ? "admin" : "anonymous");
    } catch {
      setAuth("anonymous");
    }
  }, []);

  useEffect(() => {
    if (shareToken) return; // share route manages its own access
    checkSession();
  }, [shareToken, checkSession]);

  // Drop back to the login screen when any API call reports 401.
  useEffect(() => {
    if (shareToken) return;
    const onUnauthorized = () => setAuth("anonymous");
    window.addEventListener("mn-unauthorized", onUnauthorized);
    return () => window.removeEventListener("mn-unauthorized", onUnauthorized);
  }, [shareToken]);

  if (shareToken) {
    return <SharedTrip token={shareToken} />;
  }

  if (auth === "loading") {
    return (
      <div className="min-h-screen flex items-center justify-center bg-stone-50">
        <Loader2 className="animate-spin text-vietnam-red" size={28} />
      </div>
    );
  }

  if (auth === "anonymous") {
    return <Login onSuccess={() => setAuth("admin")} />;
  }

  return <App />;
}
