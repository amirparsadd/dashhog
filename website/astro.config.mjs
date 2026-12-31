import { defineConfig } from 'astro/config'
import starlight from '@astrojs/starlight'
import { base, site } from './site.mjs'

const repository = process.env.GITHUB_REPOSITORY

export default defineConfig({
  site,
  base,
  trailingSlash: 'always',
  integrations: [
    starlight({
      title: 'DashHog',
      social: repository
        ? [{ icon: 'github', label: 'DashHog on GitHub', href: `https://github.com/${repository}` }]
        : [],
      logo: { src: '../brand/icon.svg' },
      favicon: '/favicon.svg',
      customCss: ['./src/theme.css'],
      routeMiddleware: './src/routes.ts',
      components: { Hero: './src/components/Intro.astro' },
      sidebar: [
        { label: 'Overview', slug: '' },
        { label: 'Quickstart', slug: 'local' },
        { label: 'Track an event', slug: 'events' },
        { label: 'Installation', items: [
          { label: 'Docker Compose', slug: 'docker' },
          { label: 'Native binary', slug: 'install' },
          { label: 'Kubernetes and Helm', slug: 'kubernetes' },
        ] },
        { label: 'Operations', items: [
          { label: 'Configuration', slug: 'configuration' },
          { label: 'Scaling and recovery', slug: 'scaling' },
          { label: 'Size and startup vs PostHog', slug: 'benchmark' },
        ] },
      ],
    }),
  ],
})
