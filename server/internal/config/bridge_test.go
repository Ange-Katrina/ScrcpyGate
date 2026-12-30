package config

import "testing"

// TestBridgeGateway accepts only the default IPv4 gateway, never an entire container subnet.
func TestBridgeGateway(t *testing.T) {
	routes := "Iface Destination Gateway Flags\neth0 000012AC 00000000 0001\neth0 00000000 010012AC 0003\n"
	if got := bridgeGateway(routes); got != "172.18.0.1" {
		t.Fatal(got)
	}
	for _, routes := range []string{"", "eth0 00000000 XXXXXXXX", "eth0 00000000 00000000 0001", "eth0 000012AC 010012AC 0003"} {
		if got := bridgeGateway(routes); got != "" {
			t.Fatal(got)
		}
	}
}
