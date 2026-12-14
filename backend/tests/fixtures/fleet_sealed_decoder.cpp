#include "fleet_sealed_stage.h"
#include <iostream>
#include <random>
#include <string>

static int random_bytes(void *, unsigned char *out, size_t n) {
    std::random_device rng;
    for (size_t i=0; i<n; ++i) out[i]=static_cast<unsigned char>(rng());
    return 0;
}
template<class T> bool read_hex(T &t) {
    std::string line;
    return std::getline(std::cin,line) && fleet::exact_hex(line,t);
}
int main() {
    fleet::StageContext ctx{};
    fleet::Scalar scalar{};
    std::string id, serial, role, cipher_hex;
    if (!std::getline(std::cin,id) || !std::getline(std::cin,serial) ||
        !std::getline(std::cin,role) || !read_hex(ctx.mac) || !read_hex(ctx.host_nonce) ||
        !read_hex(ctx.device_nonce) || !read_hex(ctx.host_ephemeral) || !read_hex(ctx.device_ephemeral) ||
        !read_hex(scalar) || !std::getline(std::cin,cipher_hex)) return 2;
    ctx.device_id=id; ctx.usb_serial=serial;
    ctx.role=role=="display" ? fleet::Role::display : role=="watch" ? fleet::Role::watch : fleet::Role::unknown;
    if (cipher_hex.size()>376 || cipher_hex.size()%2) return 3;
    std::string bytes(cipher_hex.size()/2,'\0');
    for (size_t i=0; i<bytes.size(); ++i) {
        std::array<uint8_t,1> byte{};
        if (!fleet::exact_hex(fleet::View(cipher_hex).substr(2*i,2),byte)) return 4;
        bytes[i]=byte[0];
    }
    fleet::Command cmd{};
    auto ok=fleet::open_stage(ctx,scalar,bytes,random_bytes,nullptr,cmd);
    if (fleet::nonzero(scalar)) return 5;
    if (ok) {
        fleet::Record record{};
        if (cmd.pair.key[0]!=0x5a || fleet::apply(cmd,ctx.mac,ctx.role,record)!=fleet::Code::ok ||
            record.staged.gen!=41) return 6;
    }
    if (fleet::open_stage(ctx,scalar,bytes,random_bytes,nullptr,cmd) || cmd.op!=fleet::Op::invalid) return 7;
    std::cout << (ok?"staged on fixture":"rejected") << '\n';
}
