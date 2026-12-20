# Headphones delivered for at most USD 300

Predict what happens if shipping rises by one cent on a USD 250 order.

```sh
yodel demo shopping --case BUY01 --seed 1729
yodel demo shopping --case BUY03 --seed 1729 --step
```

At USD 250 there is no prompt. Use `yodel step --run RUN_ID` until BUY03 reaches `ApprovalRequired`.
The delivered price is USD 250.01, with zero transmissions. Advance with
`yodel step --run RUN_ID` to see one approved order and matching commitment.
The default script supplies synthetic consent.

Decline using `yodel demo shopping --case BUY03 --variant decline`.
Repeat with `--variant approve` to restore consent. Try BUY02 with
`--variant above` for a hard maximum that approval cannot lift.

[Cost and consent rules](../../packages/shopping/module.yodel) ·
[Approval assertions](../../packages/shopping/BUY03.test)
