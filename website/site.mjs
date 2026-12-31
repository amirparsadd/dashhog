// GitHub Pages supplies the full URL, including any project path or custom domain.
const url = new URL(process.env.PAGES_URL || 'http://localhost:4321/dashhog/')
export const site = url.origin
export const base = url.pathname.replace(/\/?$/, '/')
