import { AlertTriangle } from "lucide-react";

interface ErrorBannerProps {
  title?: string;
  message: string;
}

export function ErrorBanner({
  title = "Backend request failed",
  message,
}: ErrorBannerProps) {
  return (
    <div className="flex items-start gap-3 p-3.5 bg-rose-950/40 border border-rose-800/70 rounded text-sm text-rose-200">
      <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
      <div>
        <div className="font-medium text-rose-100">{title}</div>
        <div className="text-rose-300/90 mt-0.5 font-mono text-xs">{message}</div>
      </div>
    </div>
  );
}
