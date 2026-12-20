export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly code?: string,
  ) {
    super(message);
  }
}

export async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const result = await fetch("/api/" + url, init);
  if (!result.ok) {
    const body = await result.json().catch(() => ({}));
    throw new ApiError(
      result.status,
      typeof body.detail === "string" ? body.detail : "请求失败（HTTP " + result.status + "）",
      body.code,
    );
  }
  return result.status === 204 ? (undefined as T) : result.json();
}
