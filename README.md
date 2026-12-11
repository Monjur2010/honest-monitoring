# honest-monitoring

A small Python library for monitors that never show a failed read as healthy. A verdict engine gives every count a control count, so zero errors is proven rather than assumed, and a feed writer gives one atomic writer, one reader and a staleness check whose status is ok, unknown or broken.

## Status

In development. The first release is being prepared.

## Licence

MIT. See LICENSE.
