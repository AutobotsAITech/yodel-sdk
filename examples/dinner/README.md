# Dinner for four

Find a Friday table between 7 and 8 PM. Predict whether the controller should
try Garden Café if Bella Italia accepts the request but loses the reply.

```sh
yodel demo dinner --case DIN01 --seed 1729
yodel demo dinner --case DIN06 --seed 1729
```

DIN01 confirms Bella Italia at 7:30 immediately. In DIN06, inspect
`NonfinalMiss`. The hold remains open. At `CompleteReceipt` there is one
settlement. Count the single call across both lookups. The occasion claim
prevents a fallback booking.

Try `yodel demo dinner --case DIN07 --variant missing`. Proof never arrives.
Restore visibility by repeating DIN06. Compare the active holds in each run.

[Ranking and approval](../../packages/dinner/module.yodel) ·
[Restaurant data](../../packages/dinner/world.json) ·
[Lost reply assertions](../../packages/dinner/DIN06.test)
