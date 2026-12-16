package main

import (
	"context"
	"fmt"
	"log"
	"net"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/catalog/wire"
	"google.golang.org/grpc"
)

type catalogFixture struct {
	wire.UnimplementedGatewayInterceptorServer
}

func (catalogFixture) SnapshotProviderProfiles(context.Context, *wire.ProviderProfileSnapshotRequest) (*wire.ProviderProfileSnapshot, error) {
	return &wire.ProviderProfileSnapshot{
		Revision: "smoke-test",
		Profiles: []*wire.ProviderProfile{{
			Id:          "nvidia",
			Credentials: []*wire.ProviderProfileCredential{{Name: "api_key"}},
			Endpoints:   []*wire.NetworkEndpoint{{Host: "api.example.test", Port: 443}},
		}},
	}, nil
}

func main() {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		log.Fatal(err)
	}
	server := grpc.NewServer()
	wire.RegisterGatewayInterceptorServer(server, catalogFixture{})
	fmt.Println(listener.Addr())
	if err := server.Serve(listener); err != nil {
		log.Fatal(err)
	}
}
