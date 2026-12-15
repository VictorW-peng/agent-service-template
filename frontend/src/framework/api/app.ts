import { request } from "./client";

export interface AppInfo {
  name: string;
  welcome: string;
  suggestions: string[];
  tools: { name: string; description: string }[];
}

export interface Health {
  status: string;
  app: string;
  version: string;
  model_configured: boolean;
  template_version: string;
}

export const getAppInfo = () => request<AppInfo>("app");
export const getHealth = () => request<Health>("health");
