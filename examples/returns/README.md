# Return the shoes

Request the full USD 80 on the original payment method. Predict whether
delivery alone closes the return.

```sh
yodel demo returns --case RET01 --seed 1729
yodel demo returns --case RET01 --variant restart
```

The label settles the merchant opening. Delivery on day three leaves the
objective pending. On day five the original capture has 8,000 net cents
posted and the objective succeeds. There is no refund write.

Run `yodel demo returns --case RET06` to see why repeating a transaction ID
cannot double the credit. Compare the distinct second payment with RET01's
single posting. Replaying the original restores the simple history.

[Payment evidence](../../packages/returns/module.yodel) ·
[Delivery and posting assertions](../../packages/returns/RET01.test)
