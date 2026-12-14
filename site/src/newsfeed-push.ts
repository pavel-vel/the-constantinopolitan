type PushSubscription = {
  optedIn: boolean;
  optIn(): Promise<void>;
  optOut(): Promise<void>;
  addEventListener(event: "change", listener: () => void): void;
};

type OneSignalSDK = {
  init(options: Record<string, unknown>): Promise<void>;
  User: { PushSubscription: PushSubscription };
  Notifications: {
    isPushSupported(): boolean;
    addEventListener(event: "permissionChange", listener: () => void): void;
  };
};

export function setupNewsfeedPush() {
  const follow = document.querySelector<HTMLElement>("[data-push-app-id]");
  const button = follow?.querySelector<HTMLButtonElement>(".follow-button");
  const status = follow?.querySelector<HTMLElement>(".follow-status");
  const help = follow?.querySelector<HTMLElement>(".follow-help");
  const appId = follow?.dataset.pushAppId;
  const path = follow?.dataset.pushPath;
  if (!button || !status || !help || !appId || !path) return;

  const app = window as Window & { OneSignalDeferred?: ((sdk: OneSignalSDK) => Promise<void>)[] };
  const loader = document.createElement("script");
  loader.src = "https://cdn.onesignal.com/sdks/web/v16/OneSignalSDK.page.js";
  loader.async = true;
  const unavailable = () => { status.textContent = "Browser alerts are unavailable right now."; };
  const timeout = window.setTimeout(unavailable, 10000);
  loader.addEventListener("error", () => {
    window.clearTimeout(timeout);
    status.textContent = "The notification service couldn’t load.";
    help.hidden = false;
  }, { once: true });
  app.OneSignalDeferred ??= [];
  app.OneSignalDeferred.push(async (sdk) => {
    try {
      await sdk.init({
        appId,
        serviceWorkerPath: path.slice(1) + "OneSignalSDKWorker.js",
        serviceWorkerParam: { scope: path },
        welcomeNotification: { disable: true },
        promptOptions: { slidedown: { prompts: [{ type: "push", autoPrompt: false }] } },
      });
      window.clearTimeout(timeout);
      if (!sdk.Notifications.isPushSupported()) {
        status.textContent = "Browser alerts aren’t supported in this browser.";
        return;
      }

      const subscription = sdk.User.PushSubscription;
      const sync = () => {
        const denied = Notification.permission === "denied";
        button.textContent = subscription.optedIn ? "Unfollow News" : "Follow News";
        button.disabled = denied && !subscription.optedIn;
        status.textContent = denied ? "Allow notifications in your browser settings to follow News." : "";
      };
      subscription.addEventListener("change", sync);
      sdk.Notifications.addEventListener("permissionChange", sync);
      sync();
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          if (subscription.optedIn) await subscription.optOut();
          else await subscription.optIn();
          sync();
        } catch {
          sync();
          unavailable();
        }
      });
    } catch {
      window.clearTimeout(timeout);
      unavailable();
    }
  });
  document.head.append(loader);
}
