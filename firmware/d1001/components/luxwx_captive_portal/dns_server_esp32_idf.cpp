#include "dns_server_esp32_idf.h"
#ifdef USE_ESP32

#include "esphome/core/log.h"
#include "esphome/core/hal.h"
#include "esphome/components/socket/socket.h"
#include <lwip/sockets.h>
#include <lwip/inet.h>

namespace esphome::captive_portal {

static const char *const TAG = "captive_portal.dns";

static constexpr uint16_t DNS_PORT = 53;
static constexpr uint16_t DNS_QR_FLAG = 1 << 15;
static constexpr uint16_t DNS_OPCODE_MASK = 0x7800;
static constexpr uint16_t DNS_QTYPE_A = 0x0001;
static constexpr uint16_t DNS_QCLASS_IN = 0x0001;
static constexpr uint16_t DNS_ANSWER_TTL = 300;

struct DNSHeader {
  uint16_t id;
  uint16_t flags;
  uint16_t qd_count;
  uint16_t an_count;
  uint16_t ns_count;
  uint16_t ar_count;
} __attribute__((packed));

struct DNSQuestion {
  uint16_t type;
  uint16_t dns_class;
} __attribute__((packed));

struct DNSAnswer {
  uint16_t ptr_offset;
  uint16_t type;
  uint16_t dns_class;
  uint32_t ttl;
  uint16_t addr_len;
  uint32_t ip_addr;
} __attribute__((packed));

void DNSServer::start(const network::IPAddress &ip) {
  this->server_ip_ = ip;
  this->socket_ = socket::socket_ip_loop_monitored(SOCK_DGRAM, IPPROTO_UDP);
  if (this->socket_ == nullptr) {
    ESP_LOGE(TAG, "Socket create failed");
    return;
  }
  int enable = 1;
  this->socket_->setsockopt(SOL_SOCKET, SO_REUSEADDR, &enable, sizeof(enable));
  struct sockaddr_storage server_addr = {};
  socklen_t addr_len = socket::set_sockaddr_any((struct sockaddr *) &server_addr, sizeof(server_addr), DNS_PORT);
  int err = this->socket_->bind((struct sockaddr *) &server_addr, addr_len);
  if (err != 0) {
    ESP_LOGE(TAG, "Bind failed: %d", errno);
    this->socket_ = nullptr;
    return;
  }
}

void DNSServer::stop() {
  if (this->socket_ != nullptr) {
    this->socket_->close();
    this->socket_ = nullptr;
  }
}

void DNSServer::process_next_request() {
  if (this->socket_ == nullptr || !this->socket_->ready()) {
    return;
  }
  struct sockaddr_in client_addr;
  socklen_t client_addr_len = sizeof(client_addr);
  int fd = this->socket_->get_fd();
  if (fd < 0) return;

  ssize_t len = recvfrom(fd, this->buffer_, sizeof(this->buffer_), MSG_DONTWAIT,
                         (struct sockaddr *) &client_addr, &client_addr_len);
  if (len < 0) {
    if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
      ESP_LOGE(TAG, "recvfrom failed: %d", errno);
    }
    return;
  }
  if (len < static_cast<ssize_t>(sizeof(DNSHeader) + 1)) return;

  DNSHeader *header = (DNSHeader *) this->buffer_;
  uint16_t flags = ntohs(header->flags);
  uint16_t qd_count = ntohs(header->qd_count);

  if ((flags & DNS_QR_FLAG) || (flags & DNS_OPCODE_MASK) || qd_count != 1) return;

  uint8_t *ptr = this->buffer_ + sizeof(DNSHeader);
  uint8_t *end = this->buffer_ + len;
  while (ptr < end && *ptr != 0) {
    uint8_t label_len = *ptr;
    if (label_len > 63) return;
    if (ptr + label_len + 1 > end) return;
    ptr += label_len + 1;
  }
  if (ptr >= end || *ptr != 0) return;
  ptr++;

  if (ptr + sizeof(DNSQuestion) > end) return;

  DNSQuestion *question = (DNSQuestion *) ptr;
  uint16_t qtype = ntohs(question->type);
  uint16_t qclass = ntohs(question->dns_class);

  if (qclass != DNS_QCLASS_IN) return;

  size_t question_end = (ptr + sizeof(DNSQuestion)) - this->buffer_;
  // The reply carries the question and at most one answer: a query's other records (EDNS0's OPT)
  // are not sent back, so they are not counted.
  header->ns_count = 0;
  header->ar_count = 0;

  if (qtype == DNS_QTYPE_A) {
    // A record — respond with our IP
    header->flags = htons(DNS_QR_FLAG | 0x8400);  // QR + AA
    header->an_count = htons(1);

    size_t answer_offset = question_end;
    if (answer_offset + sizeof(DNSAnswer) > sizeof(this->buffer_)) return;

    DNSAnswer *answer = (DNSAnswer *) (this->buffer_ + answer_offset);
    answer->ptr_offset = htons(0xC000 | sizeof(DNSHeader));
    answer->type = htons(DNS_QTYPE_A);
    answer->dns_class = htons(DNS_QCLASS_IN);
    answer->ttl = htonl(DNS_ANSWER_TTL);
    answer->addr_len = htons(4);

    ip4_addr_t addr = this->server_ip_;
    answer->ip_addr = addr.addr;

    size_t response_len = answer_offset + sizeof(DNSAnswer);
    this->socket_->sendto(this->buffer_, response_len, 0,
                          (struct sockaddr *) &client_addr, client_addr_len);
  } else {
    // AAAA, HTTPS, SVCB, etc. — reply with zero answers (NOERROR).
    // This tells the client "name exists, no records of this type"
    // so it falls back to A immediately instead of waiting for timeout.
    header->flags = htons(DNS_QR_FLAG | 0x8400);  // QR + AA
    header->an_count = htons(0);

    this->socket_->sendto(this->buffer_, question_end, 0,
                          (struct sockaddr *) &client_addr, client_addr_len);
  }
}

}  // namespace esphome::captive_portal
#endif  // USE_ESP32
