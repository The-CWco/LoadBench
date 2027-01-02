// Orders only: every shopper places and pays an order. The write-only load (writes.js) without the cart-only shoppers.
import { build } from './writes.js';
export function suite(A) { return build(A, 0); }
