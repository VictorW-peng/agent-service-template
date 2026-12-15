import type { Ref } from "react";

const paths = {
  mark: "M3 7 12 2l9 5-9 5z M3 12l9 5 9-5 M3 17l9 5 9-5",
  sidebar: "M3 4h18v16H3z M9 4v16",
  search: "M16 16l5 5 M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0",
  newChat: "M4 17a8.5 8.5 0 1 1 4 3l-5 1z M8 11.5h7 M11.5 8v7",
  share: "M13 4l8 7-8 7v-4c-5 0-8 1-11 5 1-7 5-10 11-10z",
  close: "M6 6l12 12 M18 6 6 18",
  delete: "M3 6h18 M9 6V3h6v3 M6 6l1 15h10l1-15",
  chat: "M3 4h18v13H9l-5 4v-4H3z",
};
export function Icon({ name }: { name: keyof typeof paths }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24">
      <path d={paths[name]} />
    </svg>
  );
}
export function IconButton({
  name,
  label,
  onClick,
  disabled = false,
  autoFocus = false,
  ref,
}: {
  name: keyof typeof paths;
  label: string;
  onClick: () => void;
  disabled?: boolean;
  autoFocus?: boolean;
  ref?: Ref<HTMLButtonElement>;
}) {
  return (
    <button
      ref={ref}
      autoFocus={autoFocus}
      className="icon-btn"
      type="button"
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={onClick}
    >
      <Icon name={name} />
    </button>
  );
}
