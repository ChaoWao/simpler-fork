# Qwen wsesim Gate/up input packet placement

Date **2026-11-30**.

## Transfer geometry

The high-column Gate/up partition starts at column 888. The 136-value
suffix of the residual lane ending at 1024 and the 512-value lane starting
at 1024 come from different Attention residual owners. In both Qwen
decode inputs, 431 consumers use two cross-Core reads for that pair.
Local reads and singleton Gate/up partitions have separate paths.

One contiguous packet lets the consumer read the two lossless records
in one transfer. The receiver publishes both Gate/up input words after
normalization. Arithmetic and the BF16 rounding sequence stay the same.

## Real decode comparisons

The control included Down local-prefix computation. Each prototype ran
the two complete Qwen3-1.7B decode inputs at position 511. An independent
audit compared tensors bit for bit and matched the changed transfer
rows to their producer and consumer words. The baseline had 8,958
cross-Core copies in either case and payload totals of 5,228,967 and
5,229,903 bytes.

- Appending the suffix after the full lane or placing it in a fixed prefix
  slot reduced the copy count to 8,555. Of the original reads, 431 were
  combined. Forwarding the suffix added 28 copies and 5,368 / 5,367 bytes.
  A fixed prefix slot lets the short packet travel while the full lane is
  still packing.
- Retaining the adjacent owner's existing input reduced the count to
  8,623 at identical byte totals. The owner already needed the suffix in
  22 layers. This path depended on its consumer PE entering Gate/up and
  taking that read. On Primary, the median interval from the later native
  publication to Gate/up completion rose to 1.18×. Alternate measured
  0.96× on the same interval. These ratios use two controls on the same
  Worker and the mean of their intervals in each round.
- In 17 layers the adjacent owner needs only the suffix, so its existing
  read can become a producer write with the same payload. The producer
  places the suffix at the end of a fixed prefix slot so there is no
  dependency on the full-lane packet length. This gave 8,703 copies at
  identical byte totals. Median Gate/up completion intervals were 0.92×
  and 1.06×. The controls themselves measured 0.91× and 1.02×.
- Selecting at publication time lets the full-lane owner use the joined
  packet only if the suffix has arrived. Otherwise consumers can start
  reading the full lane without waiting for the suffix. The two complete
  captures avoided 135 and 105 copies. The paired runs avoided 60–105 and
  45–90 copies, respectively, at the original byte totals. Gate/up
  completion intervals were 1.05× and 1.02×. The full FFN intervals were
  1.07× and 1.05×. Readiness mode selection also needs an extra application
  synchronization word per eligible layer.

Re-encoding both raw records as one exponent stream saved just 58 and
60 bytes across the 28 distinct combined packets. Using already
normalized BF16 values changed the same totals by 46 and 74 bytes.
The encoding check used the captured activations, RMS scale and
checkpoint gamma.

The complete decodes produced bitwise equal tensors in both cases for
each prototype. The default retains independent reads so each PE can use
its first input when it arrives. Revisit joined packets when the two
records share a producer or when hardware measurements quantify the
benefit of issuing fewer copies.

A follow-up paired the 17-layer producer-write variant with the
earlier K-prefix fetch in QKV. It still avoided 255 copies on each
input at the original byte totals. Compared with K-prefix fetch alone,
the paired median FFN interval was 1.07× on Primary and 1.04× on
Alternate. K-prefix timing kept its improvement. Keep this packet
layout in the experiment while the standard deployment uses separate
reads.
