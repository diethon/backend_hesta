package com.hesta.backend.config.mqtt;

import lombok.extern.slf4j.Slf4j;
import org.eclipse.paho.client.mqttv3.MqttConnectOptions;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.integration.annotation.IntegrationComponentScan;
import org.springframework.integration.annotation.ServiceActivator;
import org.springframework.integration.channel.DirectChannel;
import org.springframework.integration.channel.PartitionedChannel;
import org.springframework.integration.mqtt.support.MqttHeaders;
import org.springframework.integration.core.MessageProducer;
import org.springframework.integration.mqtt.core.DefaultMqttPahoClientFactory;
import org.springframework.integration.mqtt.core.MqttPahoClientFactory;
import org.springframework.integration.mqtt.inbound.MqttPahoMessageDrivenChannelAdapter;
import org.springframework.integration.mqtt.outbound.MqttPahoMessageHandler;
import org.springframework.integration.mqtt.support.DefaultPahoMessageConverter;
import org.springframework.messaging.MessageChannel;
import org.springframework.messaging.MessageHandler;

@Slf4j
@Configuration
@IntegrationComponentScan(basePackages = "com.hesta.backend.config.mqtt")
public class MqttConfig {

    @Value("${mqtt.broker.url}")
    private String brokerUrl;

    @Value("${mqtt.client.id}")
    private String clientId;

    @Value("${mqtt.username:}")
    private String username;

    @Value("${mqtt.password:}")
    private String password;

    @Value("${mqtt.topic.default:hesta/outbound}")
    private String defaultTopic;

    @Value("${mqtt.topic.prefix:hesta/nodes}")
    private String topicPrefix;

    @Value("${mqtt.inbound.auto-startup:true}")
    private boolean inboundAutoStartup;

    @Bean
    public MqttPahoClientFactory mqttClientFactory() {
        DefaultMqttPahoClientFactory factory = new DefaultMqttPahoClientFactory();
        MqttConnectOptions options = new MqttConnectOptions();
        options.setServerURIs(new String[] { brokerUrl });
        if (!username.isEmpty()) {
            options.setUserName(username);
        }
        if (!password.isEmpty()) {
            options.setPassword(password.toCharArray());
        }
        options.setAutomaticReconnect(true);
        options.setCleanSession(true);
        options.setConnectionTimeout(10);
        factory.setConnectionOptions(options);
        log.info("Configured MQTT Client Factory for broker: {}", brokerUrl);
        return factory;
    }

    // ===============================================
    // OUTBOUND (Publish to MQTT Broker)
    // ===============================================
    @Bean
    public MessageChannel mqttOutboundChannel() {
        return new DirectChannel();
    }

    @Bean
    @ServiceActivator(inputChannel = "mqttOutboundChannel")
    public MessageHandler mqttOutbound() {
        MqttPahoMessageHandler messageHandler = new MqttPahoMessageHandler(clientId + "_out", mqttClientFactory());
        messageHandler.setAsync(true);
        messageHandler.setDefaultTopic(defaultTopic);
        return messageHandler;
    }

    // ===============================================
    // INBOUND (Subscribe from MQTT Broker)
    // ===============================================
    /**
     * Inbound messages are handled on {@code partitions} threads instead of Paho's single callback thread,
     * so one device's slow DB write never delays another device's ACK. The partition key is the topic without
     * its last segment (.../devices/{id}), so /state, /telemetry and /ack of one device stay in order.
     */
    @Bean
    public MessageChannel mqttInputChannel(@Value("${mqtt.inbound.partitions:4}") int partitions) {
        PartitionedChannel channel = new PartitionedChannel(partitions, message -> {
            String topic = String.valueOf(message.getHeaders().get(MqttHeaders.RECEIVED_TOPIC));
            int lastSlash = topic.lastIndexOf('/');
            return lastSlash > 0 ? topic.substring(0, lastSlash) : topic;
        });
        // preSend runs on the Paho thread before queueing: command ACKs resolve without waiting behind DB work.
        channel.addInterceptor(new org.springframework.messaging.support.ChannelInterceptor() {
            @Override
            public org.springframework.messaging.Message<?> preSend(org.springframework.messaging.Message<?> message, MessageChannel ch) {
                com.hesta.backend.service.impl.MqttDeviceCommandServiceImpl.resolveFromInbound(
                        String.valueOf(message.getHeaders().get(MqttHeaders.RECEIVED_TOPIC)), String.valueOf(message.getPayload()));
                return message;
            }
        });
        return channel;
    }

    @Bean
    public MessageProducer inbound() {
        // Subscribe wildcard phù hợp contract HES-42
        String[] topics = {
                topicPrefix + "/+/devices/+/state",
                topicPrefix + "/+/devices/+/ack",
                topicPrefix + "/+/devices/+/response",
                topicPrefix + "/+/response",
                topicPrefix + "/+/devices/+/sensor",
                topicPrefix + "/+/devices/+/status",
                topicPrefix + "/+/devices/+/telemetry",
                topicPrefix + "/+/devices/+/event",
                topicPrefix + "/+/discovery",
                topicPrefix + "/+/register",
                topicPrefix + "/+/catalog",
                topicPrefix + "/+/status",
                topicPrefix + "/+/pong",
                topicPrefix + "/+/ota/#",
                "hesta/device/+/ack",
                "hesta/device/+/state",
                "hesta/sensor/fall-detection/#",
                "hesta/sensor/camera/#",
                "hesta/sensor/radar/+/event",
                "hesta/emergency/#"
        };

        MqttPahoMessageDrivenChannelAdapter adapter =
                new MqttPahoMessageDrivenChannelAdapter(clientId + "_in", mqttClientFactory(), topics);
        adapter.setCompletionTimeout(5000);
        adapter.setConverter(new DefaultPahoMessageConverter());
        adapter.setQos(1);
        adapter.setOutputChannelName("mqttInputChannel");
        adapter.setAutoStartup(inboundAutoStartup);
        return adapter;
    }
}
