import { defineRouteMiddleware } from '@astrojs/starlight/route-data'

export const onRequest = defineRouteMiddleware(({ locals }) => {
  const route = locals.starlightRoute
  if (route.entry.id !== '404') return
  // Pages serves 404.html at arbitrary missing URLs. There is no canonical /404/ page.
  route.head = route.head.filter(({ attrs }) =>
    attrs?.rel !== 'canonical' && attrs?.property !== 'og:url'
  )
})
