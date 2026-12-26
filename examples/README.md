# Simulation guide

1. [Reserve dinner](dinner/README.md) and recover a lost reply.
2. [Shop for headphones](shopping/README.md) and inspect consent at USD 250.01.
3. [Return shoes](returns/README.md) and verify posted credit.

[Take a price from either of two catalogs](purchase-sources/README.md) shows parameters,
evidence requirements and native scenarios.

Use `yodel demo dinner --list` to see each case and its ordered variants.
Omitting a case or variant selects the first one. Use `--step` to view the
first checkpoint, then `yodel step --run RUN_ID` to advance. Replace RUN_ID
with the printed ID. Every demonstration uses synthetic data.

`yodel inspect --run RUN_ID` reads the complete history.
`yodel reset --run RUN_ID` rewinds the cursor. Run the printed replay command
to check the sealed decisions without dispatching again. The installed CLI
stores runs under `.yodel/runs` in your current directory. Keep that directory
when saving a tutorial. Identical content has the same run ID.

## Engineering references

* [Marketplace inquiry](../fixtures/inquiry/module.yodel) covers clarification and approval limits.
* [Accounting](../packages/accounting.ap/README.md) covers conditional append and proof.
* [Independent order-line mutation](../packages/refund/module.yodel) exercises exclusion.
