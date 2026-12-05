export function RouteMark() {
  return <svg className="route-mark" viewBox="0 0 38 38" aria-hidden="true">
    <path d="M8 29 19 19 29 8M8 10l11 9 11 10" />
    <circle cx="8" cy="10" r="4" />
    <circle cx="8" cy="29" r="4" />
    <circle cx="29" cy="8" r="4" />
    <circle cx="30" cy="29" r="4" />
    <circle cx="19" cy="19" r="4" />
  </svg>
}

export function Brand({ subtitle }: { subtitle?: string }) {
  return <span className="brand"><RouteMark /><span><b>МедМаршрут</b>{subtitle && <small>{subtitle}</small>}</span></span>
}
