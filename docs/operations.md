# Operations and rollout plan

The service has been installed in a dedicated namespace and a separate protected route has been configured. Anonymous requests, OAuth discovery and authenticated hosted connector calls have been checked; live revocation remains unverified. Keep site-specific hostnames, Access settings, identities and credentials outside this public repository. The service exposes logs and events, which can contain sensitive data and hostile instructions. Grant access only to clients allowed to read every configured namespace.

## Prerequisites

- A cluster with namespace-scoped Role and RoleBinding support, a working in-cluster API Service, and DNS connectivity. Verify NetworkPolicy enforcement for the CNI in use.
- A reviewed and scanned immutable image digest available to the cluster. Build and scan the image in CI, then publish it to an authorized registry; don't substitute a mutable tag.
- An explicit namespace policy. For a limited scope, create the namespaces before installation and grant the operator permission to create Roles and RoleBindings there. `allNamespaces: true` instead creates a read-only ClusterRole and ClusterRoleBinding, covering all current and future namespaces, including system namespaces; this requires cluster-scoped RBAC privileges. These permissions do not include the Secrets API or writes. However, Kubernetes supplies complete pod specs to the service account, and those specs may contain literal credentials or Secret references. Logs and events may also contain sensitive data.
- For hosted access, a separate Cloudflare Access application with Managed OAuth, a dedicated audience and an explicit identity policy, plus a route through the existing connector. Do not reuse an existing application's audience merely to avoid provisioning a separate policy. The origin must verify the assertion on every request. A Cloudflare API credential must be scoped to the needed account and zone operations; never commit it or print it in logs.
- The chart creates a ClusterIP Service without an ingress; the [NetworkPolicy](#network-policy) is off by default. ClusterIP does not prevent other pods from connecting. Arrange and verify network isolation appropriate to the cluster. Cloudflare mode requires origin TLS, and the connector must verify the origin certificate using the correct server name and trust chain. Do not expose the Kubernetes API.

## Configuration

For a private, isolated test, use a strong random bearer token supplied in a Kubernetes Secret under key `token`, set `authMode: bearer`, reference that Secret with `tokenSecret`, and choose either `namespaces` or `allNamespaces: true` plus an immutable `image` digest. Bearer mode is not suitable for a public endpoint. Token changes require a server restart.

For Cloudflare Access, set `authMode: cloudflare`, `accessIssuer`, `accessAudience`, `accessEmails`, and `tlsSecret` in a private values file. The TLS Secret must contain `tls.crt` and `tls.key`; the certificate must be trusted by the connector and valid for its configured origin server name. Restart the Deployment after certificate rotation because the process loads the certificate at startup. Set `allowedOrigins` only to exact browser origins that should be allowed; requests without an Origin still require authentication. Run `helm lint` and `helm template` using that private file and check the generated RBAC. Do not upload private rendered manifests or values to the public repository. Store sensitive configuration with appropriate Kubernetes RBAC, and avoid putting it into CI logs.

The expanded chart grants read-only access to workload, service, endpoint and pod metrics resources within the chosen namespace scope. Node status and node metrics are disabled unless `clusterScopedDiagnostics: true`; this setting is independent of `allNamespaces`. These permissions allow the service account to read complete workload specs from the API, including literal environment values or Secret references, although tools return selected fields only. Never grant Secret or mutation permissions to work around a diagnostic failure.

If a metrics tool reports unavailable, check whether the `metrics.k8s.io` API and Metrics Server are installed and ready. Metrics backends may ignore paging limits; use the optional exact `name` argument for an item beyond a truncated list. If a tool returns a sanitized denial, check the namespace scope and effective RBAC. An oversized aggregate response fails closed; retry with narrower tools. If ChatGPT does not show newly deployed tools, follow [the metadata and app refresh instructions](metadata-and-chatgpt.md).

Install in a staging namespace and test an anonymous request, a valid authorized client, a denied identity and namespace, current and previous logs, restart and API failures, and log caps. Verify the connector reaches only the intended Service. Before and after any approved routing change, verify the existing endpoint independently without disclosing its hostname or credentials. Validate OAuth discovery and token revocation at the edge: origin-side JWT validation alone does not immediately revoke an already issued assertion.

## Network policy

Set `networkPolicy.enabled: true` and list the allowed peers in `networkPolicy.ingressFrom`, using the Kubernetes `NetworkPolicyPeer` form. The policy allows those peers to reach TCP port 8080 and nothing else. Egress is not restricted. Keep real selectors and addresses in the private values file.

Policies are additive. If any other policy in the namespace also selects this pod, for example an allow-all or same-namespace ingress rule, the pod admits the union of both, and this setting narrows nothing. The plugin may also admit traffic from the pod's own node.

Separate list items are alternatives (OR). `namespaceSelector` and `podSelector` in one item must both match (AND). The chart rejects empty or unknown selector fields, a lone `podSelector: {}`, an empty `namespaceSelector` and a `/0` prefix. It cannot judge how broad other values are: `Exists`, `NotIn`, `DoesNotExist` or a short prefix can still admit almost every pod or address, or all of them. A `networkPolicy: null` in a values file is the same as leaving it out, so the policy is not created, and an upgrade removes one created earlier.

Before enabling it on a live route:

- List the other NetworkPolicies in the namespace and check whether any selects this pod.
- Confirm that the cluster's network plugin enforces NetworkPolicy. Without enforcement the object is accepted and has no effect.
- Find out how the connector's traffic arrives. A connector that uses the host network commonly cannot be matched by `podSelector` or `namespaceSelector` and needs an `ipBlock` for the source address the service sees; behaviour depends on the network plugin. Some, such as Cilium by default, do not match node or pod addresses with `ipBlock` and need their own setting or policy type. An `ipBlock` for a node address admits every host-network process on that node, not only the connector. Traffic from the pod's own node may be admitted regardless of the policy.
- Try the peers in a non-production release first. A wrong peer cuts off the hosted route. To revert, set `networkPolicy.enabled: false` and upgrade, or roll back to the previous release revision.

The isolated kind job checks that labelled peers connect and another pod does not, and that disabling and rolling back take effect. It does not test an `ipBlock` or a host-network connector.

## Rollback

For a hosted route, remove only the route and Access application created for this service, then uninstall the release and confirm its Service, ServiceAccount and associated RBAC resources, including any ClusterRoles and ClusterRoleBindings, are gone. Keep other services untouched. Preserve the previous route configuration privately before making any route change. The isolated kind CI job verifies Helm release removal; it does not test Cloudflare rollback or production routing.
