# Qwen wsesim first-layer overlap and residual transport

Date **2026-11-30**. Verdict **retain the calendar and weight placement**.

## First-layer calendar

The Qwen3-1.7B TP36 example starts with an Embedding task, eight Groups
that compute QKV and Attention, and a resident decoder Group. Each Output
projection already waits for its Context operands. Moving the first QKV
and Attention into the resident Group lets each PE enter Output as soon
as its operands arrive. The prototype moved the first-layer QKV
readiness resets to the vocabulary phase, after all readers finish.

Both full decode cases produced bitwise equal tensors and passed the SRAM
audit. Calendar entries dropped from 10 tasks and 276 PE rows to 2 tasks
and 148 PE rows. In all 12 measured runs per input, 49 to 81 Output K-block
intervals began before the final first-layer Attention return. The
control had zero such intervals. Each input retained 8,958 cross-Core
copies and its original payload byte count.

Each comparison used six measured rounds after two warmups. One Worker
alternated two runs of the control and one prototype run per round. Both
arms used buffered application synchronization traces. The timer starts
at the first kernel entry. Ratios are medians of the prototype result
divided by the mean of the two control results in that round.

| CPU affinity | Input | First Output K block | First layer complete | Decode wall time | PE occupancy excluding recorded waits |
| ------------ | ----- | -------------------: | -------------------: | ---------------: | ------------------------------------: |
| 160 CPUs | Primary | 0.53× | 1.19× | 0.99× | 0.73× |
| 160 CPUs | Alternate | 1.17× | 2.23× | 3.22× | 0.38× |
| 320 CPUs | Primary | 0.77× | 1.45× | 1.86× | 0.84× |
| 320 CPUs | Alternate | 0.65× | 1.05× | 0.82× | 1.07× |

These simulator measurements include scheduling on a shared CPU host.
The two controls themselves varied, with median wall-time ratios from
0.45× to 1.36×. Revisit fusion when individual PEs can do useful work
while waiting for their first inputs, or when a controlled host
comparison establishes better whole-run occupancy.

## Residual traffic

From the captured BF16 values, an ideal selector for an additional
two-bit absolute exponent code could save 10,345 bytes on Primary and
9,833 bytes on Alternate. The estimate lets each residual record keep
its current representation whenever the new one is larger. The savings
are about 0.2% of total cross-Core payload. The format would add encode
and decode work to the publishing and consuming PEs.

An offline Down placement search kept collector and final residual
owners fixed. It considered assignments in the producing band for the
first three Down column groups. It preserved each group's overlap
with Output work, allowed no increase in remote read count, and used
the current packed-range rotation rules. Under those constraints it
could avoid routing 20,160 of 525,376 BF16 rows in the FFN gathers.
Keeping the same bound on heavy Gate/up publishers per group reduced
the estimate to 10,624 rows. Enforcing the 96 MiB weight boundary across
all layers preserved the 10,624-row estimate. Optimizing each layer
independently had put Core 18's weights 829 KiB into Scratch.

The first capacity-constrained deployment passed both independent
references and the SRAM audit. It produced bitwise equal results
relative to the control. The measured cross-Core payload fell by
15,921 bytes on Primary and 15,884 bytes on Alternate. The count
remained at 8,958 in each case. The smallest weight-to-Scratch gap fell
from 1,673 KiB to 133 KiB. In six paired rounds per input, median
time from Attention RMS publication to the final Hidden archive
publication came to 0.79× on Primary and 1.06× on Alternate. The
two control runs gave 1.16× and 1.03× for the same interval.

The next search also considered cores that already produce a direct
boundary slice. Prioritizing whole copies saved 16 of 661 remote FFN
gathers in each decode and shortened other gathers. Total cross-Core
payload fell by 27,176 and 27,134 bytes on Primary and Alternate. The
largest weight image ended 387 KiB below Scratch. Both inputs passed
the SRAM audit and produced bitwise equal outputs. Only FFN gathers
changed in the cross-Core transfer totals.

With separate Workers the median FFN intervals were 0.59× and 1.11×.
Primary showed almost the same timing change in layers with and without
relocations. A second comparison alternated both deployments at the
same SRAM addresses in one Worker. It measured the FFN interval at
1.70× and 1.08×, and occupancy excluding recorded waits at 0.24× and
1.14×. Keep the current placement while evaluating changes that let a
Down PE compute from available activation rows during an FFN gather.

The current Primary trace has 11 Down K-block prefixes across six
layers whose BF16 rows are already in the consumer's SRAM and skipped
by its remote gather. Ten producers published those rows before the
final producer for the same collector, with a 584 µs median lead.
Each prefix ends at an existing FP32 accumulation boundary. The lead
is an opportunity to overlap work in the simulator.

The local-prefix implementation keeps that accumulation order and
continues from the FP32 sum after the FFN gather. In a four-arm comparison
on one Worker, the immediate readiness check began a median of 10.5
prefixes early on each input. Its affected PEs reached Down compute
completion at 0.99× the controls' median intervals after the corresponding
remote range was published. Waiting for the existing local Gate/up
producers let 43 to 44 prefixes begin early at the median and reduced
that completion interval to 0.84× and 0.85×.

The Host now computes the selected column ranges during deployment.
In the final paired comparison, the affected PEs completed Down
compute at 0.845× the control interval on both inputs. Whole-decode
elapsed time varied between the controls and across inputs. Each
complete decode preserved the transfer count, routes and packed
payload sizes, and the outputs matched the control bit for bit.

## Gate activation lookup

A separate experiment put 1,280 rounded SiLU values in each Core's
existing metadata reservation. The table covered the BF16 magnitude
interval [0.25, 8). Other magnitudes used the original computation.
All entries matched the C++ calculation on the AArch64 simulator host.
Both full decodes passed the numerical and SRAM checks and produced
the original transfer totals.

The two control runs and the prototype shared a Worker and the same
deployed images. Across six measured rounds per input, the Gate/up
finishers' median fold interval rose to 1.12× and 1.07×. The p90 rose
to 1.17× and 1.13×. This interval includes combining carries, applying
SiLU, multiplying by Up and packing the activation rows. Keep the
original calculation on this path.

## Read historical K during QKV

The Q0/Q1 PEs fetch historical K into their existing Local SRAM pages
after computing the local QKV blocks and before acquiring the BF16
carry. Scoring uses the same pages. The new token still waits for its
K append. This moves 896 existing reads per decode without adding
copies or increasing the allocation.

In six paired rounds per input with two runs of the same control on one
Worker, the median time from Q0/Q1 publication to score publication
was 0.58× on Primary and 0.61× on Alternate. Time from Q0/Q1 publication
to Context publication was 0.73× and 0.77×. Whole-decode wall ratios
were 0.91× and 1.00×. Occupancy excluding recorded waits measured
1.00× and 1.05×. The complete captures passed the SRAM audit and
matched all reference and control tensor checks. Before the producing
Core published its carry, 681 and 671 reads had already finished.
The replay marks these transfers on the QKV stage of the issuing PE.

## Keep the first Down residual lane on its next reader

The original placement left eight lane-0 archives on a Core whose next
QKV shard did not use that lane. The adjacent Down slot was a reader,
but those two Cores shared a Gate/up pair. The Attention owner and the
prospective Down owner both needed the low-column residual range.

Moving the singleton within each affected Gate/up band separates those
owners. The final Down writes its original row range to the adjacent
Core. The next QKV reads the raw rows from that Core's Local SRAM. The
plan kept the sum of all per-Core allocations below the weight boundary.
The smallest gap between weights and scratch increased from 1,712,896
to 2,484,992 bytes.

Both complete inputs passed the SRAM and reference audits and matched
the control tensors bit for bit. Each input transferred eight fewer
Hidden archives. Total cross-Core copies fell from 8,958 to 8,950.
Measured payload fell by 5,900 bytes on Primary and 5,885 on Alternate.
The copy count across the other categories stayed the same in total.

The paired eight-layer run alternated both deployments in one Worker,
reusing the same Local SRAM addresses. The median interval from Attention
RMS publication to next-layer QKV input publication on the relocated
reader was 0.96× on Primary and 1.05× on Alternate. The eight-layer
placement stays experimental.

Moving only layer 1 keeps all four collectors on their original Cores.
Its lane-0 owner moves from Core 30 to Core 29. Layer 2 PE 0 on Core 29
uses the local BF16 rows. The FFN gather for the relocated Down rows
also carries 238 fewer bytes on both inputs. The single-layer placement
removed one cross-Core copy and saved 968 and 958 bytes over the full
decodes, with bitwise equal tensors and successful SRAM audits.

The isolated move's interval from Attention RMS to the relocated QKV
reader was 1.27× and 0.29× with 160 CPUs available, and 1.01× and 0.67×
with all 320 available. The two repeat controls on Primary varied by
1.43× and 0.55× for that interval. Whole-decode PE occupancy excluding
recorded waits fell on Primary and rose on Alternate in both runs.
Keep this move experimental until there is a placement that preserves
the traffic savings and improves utilization across both inputs.

## Publish the Down RMS scale before packing when inputs are ready

The final Down writer for lane 0 owns the RMS fold. Next-layer QKV can
load another lane while that fold is pending, but its normalization needs
the scale. A last-arrival prototype reused two words of shared sync SRAM
to give the fold to whichever residual lane finished last. It eliminated
almost all waiting in the reducer. Both captures matched the control bit
for bit, including every transfer route and payload. In paired runs the
median interval from final raw rows to all four packed archives and scale
being available increased to 1.83× and 1.75×. Publishing the scale only
after the last archive was ready increased the interval further.

The lane-0 writer can check whether the other three squared sums are
already available before encoding its own archive. If so it publishes the
scale first, keeping the original FP32 accumulation order and BF16 normalization.
If a partial is missing, lane 0 packs before waiting. This changes neither
the synchronization layout nor the producer and consumer roles.

With six paired rounds per input, the median archive-and-scale readiness
interval changed to 1.01× and 1.00×. Median consumer wait fell to 0.50×
and 0.58×. The two control repeats measured 1.06× and 0.74× for consumer
wait. In the median run, publishing the scale before the lane-0 archive
occurred in 7.5 and 6.5 of 28 layers, respectively.

## Read K while the preceding layer prepares its RMS scale

After loading its residual columns, a Q0/Q1 PE checks the shared scale
word. If the scale is pending, the PE fetches historical K into its
existing Local SRAM page before waiting for the scale. If the scale is
already published, the PE fetches K at its usual point before the QKV
carry. Both paths copy the same page once. The new token's K append
keeps its independent readiness dependency.

The five-arm comparison used one Worker, two controls and six measured
rounds per input. The median interval from residual-row completion to
the QKV carry acquire fell to 0.92× for both inputs. The p90 fell to
0.82× and 0.85×. Moving only the scale publication gave 1.64× and 0.87×
at the median. Combining both changes gave 1.00× and 0.96× and reduced
measured PE occupancy. The default uses early K reads and keeps the
original scale publication order.

In the final complete captures, 454 and 448 K reads began before the
preceding layer published its scale. Both captures passed the SRAM and
reference audits, matched the control tensors bit for bit and preserved
the transfer routes, destination offsets and payload lengths. The
animation exposes the overlap from its K-prefetch jump. The companion
swimlane shows the scale publication on its issuing PE.

## Reuse the softmax score wait to fetch historical V

The default lets the two PEs without a softmax head load V after publishing
their own scores. The owners of the softmax heads wait for all four score
slices before applying the exponentials. In the two complete captures,
251 and 242 of the 448 softmax owners had a remaining score interval at
least as long as their measured V-prefix read.

One prototype prefetched on a softmax owner whenever it saw any missing
score slice. In six paired rounds per input, the median run moved 326 and
333 of the owners' V reads before the final score. The median interval from
the final score to softmax publication changed to 1.09× and 1.16×. The
following weighted-value interval fell to 0.77× and 0.78×. Score-to-Context
medians reached 0.97× and 0.97×, while p90 rose to 1.11× and 1.03×. Using
only a pending K append as the prefetch trigger moved 153.5 and 151.5 reads
and gave score-to-Context medians of 1.02× and 0.97×. Both prototypes
preserved all cross-Core payload counts and matched the control logits
in every comparison. Keep these V scheduling variants experimental.

## Repack Gate/up pairs to use the current FFN collectors

The placement search varied the singleton and the pair directions within
each nine-Core band. It kept the Down and Output owners, the collector
Cores, the already local Down prefixes and the direct boundary slices.
Keeping the same Gate/up role on every Down or Output Core yielded no
eligible traffic reduction. Allowing those roles to change selected 15
band placements across 12 layers within the deployed weight budget.

Both full decodes matched the original tensors bit for bit and passed the
SRAM audit. The cross-Core FFN gather count fell by four and the activation
upload count fell by one.
Cross-Core copies fell from 8,958 to 8,953. Measured payload fell by 7,787
and 7,773 bytes. The smallest weight-to-scratch gap was 1,504,000 bytes,
compared with the original 1,712,896 bytes.

On one Worker with the same Local SRAM addresses, the changed layers'
median FFN interval was 0.89× and 0.93×. Whole-decode elapsed time was
1.74× and 0.78×, with repeat-control ratios of 1.07× and 1.11×. The
placement remains an experiment while the whole-run effect differs
between inputs.

## Reuse each scoring PE's local maximum in softmax

Each Attention scoring PE already produces its score slice for both query
heads. It can keep a running maximum for each head and publish the two
values with its existing score readiness word. The softmax owner reads
four local maxima before applying exponentials and summing in token order.
The eight floats fit in 32 bytes of local scratch per Core.

The first paired comparison measured last-score-to-softmax medians at
0.78× and 0.74×, and score-to-Context medians at 0.97× and 0.92×. A
second prototype split exponentiation across all four PEs and added a
barrier before the denominator sums. Its score-to-Context medians rose to
1.18× and 1.14×. The local-max implementation uses the existing score
readiness word and has no extra barrier.

The retained implementation initializes the head-wide reduction from its
first score, preserving the original maximum comparison for that token.
With six more paired rounds it gave last-score-to-softmax medians of
0.77× and 0.79×, and query-publication-to-Context medians of 1.00× and
0.92×. The query-to-Context p90 was 0.97× and 1.02×. Both complete decode
inputs matched the control tensors, transfer destinations and payloads.
The SRAM audit verified the 32-byte field and a 64-byte increase in
aligned scratch per Core.

## Align the Down column groups with available FFN slices

The baseline picks the four column groups by distance from the FFN band
edges. The placement search tried each of the four choices for the shorter
column group, keeping the 324-column accumulation step. It rejected plans
that add collector inputs to a Down group or lose an existing local
prefix. Layers 1, 10, 19 and 22 move the short group to the final column
partition. The Gate/up pairs, FFN collectors and Down output owners keep
their placement.

Both full decodes passed the SRAM audit and matched the previous tensor
outputs bit for bit. Measured cross-Core copies fell from 8,958 to 8,954.
Payload fell by 2,986 and 2,923 bytes on the two inputs. For example, layer
1 Core 16 increases its local portion of an FFN input gather from 256 to
384 rows. The packed cross-Core part fell from 1,861 to 1,620 bytes on
Primary. The smallest weight-to-scratch gap remained 1,712,896 bytes.

With the same Worker and two controls, the changed layers' median time
from Attention RMS to Hidden archive publication was 0.75× on Primary
and 0.80× on Alternate. The median Down interval after the final layer
range publication was 1.00× and 0.84×. The four cuts are now used in the
default placement.

Four Down shards are on Cores whose unpaired Gate/up shard contains the
start of one Down K block. The exporter publishes the local rows after
acquiring the four Gate/up shard words. The Down PEs accumulate from
the raw local output before loading the remaining ranges. They continue
the same FP32 partial at the next original producer boundary.

Against the cuts alone, the median completion interval after each Core's
last required FFN range was 0.89× and 0.91×. The median run started 16
and 15 of the 16 prefix computations before that range was ready. The
combined placement kept the cuts-only counts and payload totals on both
inputs.

Thirteen more layer/Core placements can precompute one complete local
producer segment inside a K block. Each Down PE holds that segment's
FP32 sum in its vocabulary scratch and merges it at its original
position. The paired comparison included six measured rounds per input
on the same Worker. The affected PEs' median time from their last
required FFN publication to local GEMV completion was 0.87× on Primary
and 0.90× on Alternate. In a median run 51 and 51.5 of the 52 PE intervals
began before that publication.

Two further probes stay experimental. Prefetching and decoding the
incoming Down carry reduced the median post-compute tail after an
already-published carry by at most 4% across the two inputs. Searching
the exact residual packets for a better 3-bit or 4-bit exponent base
found at most 20 additional bytes on Primary and none on Alternate.
