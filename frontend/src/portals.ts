export type PortalRole = 'auctioneer' | 'user' | 'admin';

export const portals = {
  auctioneer: {
    path: '/auctioneer',
    label: 'Auctioneer',
    heading: 'Auctioneer sign-in',
    purpose: 'Set up and host your auctions.',
  },
  user: {
    path: '/bidder',
    label: 'Bidder',
    heading: 'Bidder sign-in',
    purpose: 'Join assigned auctions and view your results.',
  },
  admin: {
    path: '/admin',
    label: 'Admin experiments',
    heading: 'Experiment sign-in',
    purpose: 'Run and compare bidding strategies.',
  },
} as const satisfies Record<
  PortalRole,
  { path: string; label: string; heading: string; purpose: string }
>;

export const portalRoles: readonly PortalRole[] = ['auctioneer', 'user', 'admin'];

export function portalForRole(role: PortalRole) {
  return portals[role].path;
}

export function portalFromPath(pathname: string): PortalRole | undefined {
  const path = pathname.replace(/\/+$/, '');
  return portalRoles.find((role) => portalForRole(role) === path);
}
