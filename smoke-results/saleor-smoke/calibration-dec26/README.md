# Saleor calibration, Dec 26

The probe loop on smoke data after the calibration fix. `probe-saleor-a-knee-uncal` ran with the committed calibration
(browse 1.0, from before the Dec 25 browse change) and held its first two steps; `probe-saleor-a-knee` ran with the
calibration taken from that probe's held steps and was valid (knee 16 req/s offered).
`probe-saleor-a-knee-uncal.metrics-all-steps.json` is the first probe measured the old way, over all eight steps:
browse 1.22 requests per journey over 14,353 journeys, against 4.72 over the 174 journeys of the held steps.
Only summary files are kept.
