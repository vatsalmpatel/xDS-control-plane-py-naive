run-envoy:
	docker run -p 9000:9000 -p 8080-8090:8080-8090 -it -v .:/host docker.io/envoyproxy/envoy:v1.38.0 bash