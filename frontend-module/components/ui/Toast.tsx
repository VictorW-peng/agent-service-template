import clsx from "clsx";

export interface ToastProps {
  message: string;
  tone?: "info" | "success" | "error";
  className?: string;
}

export function Toast({ message, tone = "info", className }: ToastProps) {
  if (!message) return null;
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={clsx("notice", "ag-toast", `ag-toast-${tone}`, className)}
    >
      {message}
    </div>
  );
}
