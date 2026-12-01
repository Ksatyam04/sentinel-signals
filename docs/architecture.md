# Sentinel Signals planned architecture

```mermaid
flowchart LR
    node0["Archive"]
    node1["Validate"]
    node2["Features"]
    node3["Evaluate"]
    node4["Serve version"]
    node0 --> node1 --> node2 --> node3 --> node4
```

See the product specification for implementation milestones and verification criteria.
