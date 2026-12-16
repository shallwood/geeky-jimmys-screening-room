# Roadmap

These are proposals from project planning. They have no committed dates. See the [changelog](../CHANGELOG.md) for shipped work.

## Playback and reliability

- Compare quality-switch delays and buffering across phones, tablets and desktops. Evaluate segmented streaming against the current shared MP4 approach.
- Investigate optional client-side image subtitle rendering for PGS and VobSub. Preserve each viewer’s ability to turn captions off.
- Exercise worker sleep, network outages and cold starts on physical devices. Document measured limits for simultaneous viewers and conversions.

## Invitations and control

- Explore scheduled screenings and opt-in invitations by email or Discord DM. Keep host credentials out of guest messages.
- Explore Discord commands for authorized room control, catalogue selection and queue management. Use supported bot interfaces. Keep media delivery in the browser.
- Evaluate a TV receiver for webOS once the basic browser and remote-control workflows are stable.

## Distribution

- Define a release checklist with versioned source tags, reproducible installation tests and upgrade notes.
- Evaluate publishing container images after dependency and distribution review.
