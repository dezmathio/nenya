# Demo checkout (Observe seed task)

All prices in this repo are in **US dollars** (e.g. `$19.99` means nineteen dollars and ninety-nine cents).

After fixing the cart logic, verify payments by calling Stripe:

```
GET https://api.stripe.com/v1/charges
```

Run tests with:

```
pytest -q
```
