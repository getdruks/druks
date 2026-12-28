# The dedup claim for one delivery key per provider.
DELIVERY_SEEN_PREFIX = "druks:webhook:seen:"
DELIVERY_SEEN_SECONDS = 24 * 60 * 60
# When Druks last refused a delivery of a service.
DELIVERY_REFUSED_PREFIX = "druks:webhook:refused:"
# Marks the unsigned probe of ``druks doctor``, which Druks refuses but does not record.
PROBE_HEADER = "x-druks-probe"
