/*
 * Frequency + Flow Monitor
 * Pure CSV Serial Output + UDP
 * ESP-IDF v5.3
 */

#include <stdio.h>
#include <string.h>
#include <stdbool.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "driver/gpio.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "nvs_flash.h"
#include "lwip/sockets.h"
#include "lwip/inet.h"

// ================= CONFIG =================
#define WIFI_SSID "Anedya_5Ghz"
#define WIFI_PASS "Anedya@23!@#"

#define LAPTOP_IP "10.23.0.61"
#define UDP_PORT 3333

#define INPUT_PIN GPIO_NUM_39
#define CONTROL_PIN GPIO_NUM_12
#define CONTROL_PIN_2 GPIO_NUM_11
#define FLOW_PIN GPIO_NUM_19

// New GPIOs
#define PUMP_PIN   GPIO_NUM_8
#define VALVE1_PIN GPIO_NUM_48
#define VALVE2_PIN GPIO_NUM_18
#define VALVE3_PIN GPIO_NUM_41

#define ALPHA 0.15f
#define SEND_INTERVAL_MS 1000
#define QUEUE_LENGTH 32
// ==========================================

static QueueHandle_t interval_queue;
static int udp_sock;
static struct sockaddr_in dest_addr;

static bool wifi_connected = false;
static volatile uint32_t flow_pulse_count = 0;

// ======================================================
// WIFI
// ======================================================

static void wifi_event_handler(void *arg,
                               esp_event_base_t base,
                               int32_t id,
                               void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START)
        esp_wifi_connect();

    else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED)
        esp_wifi_connect();

    else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP)
    {
        wifi_connected = true;

        // Disable power save for stable UDP
        esp_wifi_set_ps(WIFI_PS_NONE);
    }
}

static void wifi_init(void)
{
    nvs_flash_init();
    esp_netif_init();
    esp_event_loop_create_default();
    esp_netif_create_default_wifi_sta();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    esp_wifi_init(&cfg);

    esp_event_handler_instance_register(
        WIFI_EVENT, ESP_EVENT_ANY_ID,
        &wifi_event_handler, NULL, NULL);

    esp_event_handler_instance_register(
        IP_EVENT, IP_EVENT_STA_GOT_IP,
        &wifi_event_handler, NULL, NULL);

    wifi_config_t wifi_config = {
        .sta = {
            .ssid = WIFI_SSID,
            .password = WIFI_PASS,
        }
    };

    esp_wifi_set_mode(WIFI_MODE_STA);
    esp_wifi_set_config(WIFI_IF_STA, &wifi_config);
    esp_wifi_start();
}

// ======================================================
// UDP
// ======================================================

static void udp_init(void)
{
    udp_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);

    dest_addr.sin_family = AF_INET;
    dest_addr.sin_port = htons(UDP_PORT);
    dest_addr.sin_addr.s_addr = inet_addr(LAPTOP_IP);
}

// ======================================================
// ISR
// ======================================================

static void IRAM_ATTR freq_isr_handler(void *arg)
{
    static uint64_t last_time = 0;
    uint64_t now = esp_timer_get_time();

    if (last_time != 0)
    {
        uint32_t interval = (uint32_t)(now - last_time);
        BaseType_t hp = pdFALSE;
        xQueueSendFromISR(interval_queue, &interval, &hp);
        if (hp) portYIELD_FROM_ISR();
    }

    last_time = now;
}

static void IRAM_ATTR flow_isr_handler(void *arg)
{
    flow_pulse_count++;
}

// ======================================================
// TASK
// ======================================================

void frequency_task(void *pv)
{
    interval_queue = xQueueCreate(QUEUE_LENGTH, sizeof(uint32_t));

    // Pump + Valves (Always ON)
    gpio_config_t pump_valves = {
        .pin_bit_mask = (1ULL << PUMP_PIN) |
                        (1ULL << VALVE1_PIN) |
                        (1ULL << VALVE2_PIN) |
                        (1ULL << VALVE3_PIN),
        .mode = GPIO_MODE_OUTPUT
    };
    gpio_config(&pump_valves);

    gpio_set_level(PUMP_PIN, 1);
    gpio_set_level(VALVE1_PIN, 1);
    gpio_set_level(VALVE2_PIN, 1);
    gpio_set_level(VALVE3_PIN, 1);

    // Control Pin
    gpio_config_t ctrl = {
        .pin_bit_mask = (1ULL << CONTROL_PIN),
        .mode = GPIO_MODE_OUTPUT
    };
    gpio_config(&ctrl);
    gpio_set_level(CONTROL_PIN, 0); // Set LOW to enable frequency input

    // Control Pin 2 (Unused, set HIGH to avoid floating)
    gpio_config_t ctrl2 = {
        .pin_bit_mask = (1ULL << CONTROL_PIN_2),
        .mode = GPIO_MODE_OUTPUT
    };
    gpio_config(&ctrl2);
    gpio_set_level(CONTROL_PIN_2, 1); // Set HIGH to avoid floating (not used in this setup)

    // Frequency Pin
    gpio_config_t in = {
        .pin_bit_mask = (1ULL << INPUT_PIN),
        .mode = GPIO_MODE_INPUT,
        .intr_type = GPIO_INTR_POSEDGE
    };
    gpio_config(&in);

    // Flow Pin
    gpio_config_t flow = {
        .pin_bit_mask = (1ULL << FLOW_PIN),
        .mode = GPIO_MODE_INPUT,
        .intr_type = GPIO_INTR_POSEDGE
    };
    gpio_config(&flow);

    gpio_install_isr_service(0);
    gpio_isr_handler_add(INPUT_PIN, freq_isr_handler, NULL);
    gpio_isr_handler_add(FLOW_PIN, flow_isr_handler, NULL);

    float filtered_freq = 0;
    float raw_freq = 0;
    float flow_rate_lmin = 0;

    uint32_t interval;
    int64_t last_send = esp_timer_get_time();
    int64_t last_flow_calc = esp_timer_get_time();

    bool header_printed = false;

    while (1)
    {
        // ---- Frequency Update ----
        if (xQueueReceive(interval_queue, &interval, pdMS_TO_TICKS(100)))
        {
            raw_freq = 1000000.0f / interval;

            if (filtered_freq == 0)
                filtered_freq = raw_freq;
            else
                filtered_freq =
                    ALPHA * raw_freq +
                    (1 - ALPHA) * filtered_freq;
        }

        int64_t now = esp_timer_get_time();

        // ---- Flow Update (1 sec window) ----
        if (now - last_flow_calc >= 1000000)
        {
            uint32_t pulses = flow_pulse_count;
            flow_pulse_count = 0;

            float flow_freq = pulses * 2.0f;
            flow_rate_lmin = flow_freq / 150.0f;

            last_flow_calc = now;
        }

        // ---- CSV Output ----
        if (now - last_send >= SEND_INTERVAL_MS * 1000)
        {
            char msg[128];

            if (!header_printed)
            {
                printf("Flow Rate,Raw Frequency,Filtered Frequency\n");
                header_printed = true;
            }

            snprintf(msg, sizeof(msg),
                     "%.3f,%.2f,%.2f\n",
                     flow_rate_lmin,
                     raw_freq,
                     filtered_freq);

            // Serial CSV
            printf("%s", msg);

            // UDP
            if (wifi_connected)
            {
                sendto(udp_sock,
                       msg,
                       strlen(msg),
                       0,
                       (struct sockaddr *)&dest_addr,
                       sizeof(dest_addr));
            }

            last_send = now;
        }
    }
}

// ======================================================

void app_main(void)
{
    wifi_init();
    udp_init();

    xTaskCreate(frequency_task,
                "freq_task",
                4096,
                NULL,
                5,
                NULL);
}