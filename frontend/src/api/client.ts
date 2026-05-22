import axios from "axios";

const api = axios.create({
  baseURL: "/",
  // Send the session cookie on every request (same-origin in dev via the Vite
  // proxy, and behind the Cloudflare Tunnel in production).
  withCredentials: true,
});

// When the owner session expires or is missing, the API answers 401. Broadcast
// it so the app can drop back to the login screen. Share (visitor) flows handle
// their own 401s locally, so they opt out via the `x-mn-skip-auth-redirect`
// header on their requests.
api.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error?.response?.status;
    const skip = error?.config?.headers?.["x-mn-skip-auth-redirect"];
    if (status === 401 && !skip) {
      window.dispatchEvent(new CustomEvent("mn-unauthorized"));
    }
    return Promise.reject(error);
  }
);

export default api;
