// Host serial fixture. The staged/active transitions are the firmware's C++,
// not a separate implementation. stdin/stdout substitute for UART.
#include "fleet_pairing.h"
#include <iostream>
#include <string>

int main(int argc, char **argv) {
    if (argc != 3) return 1;
    const std::string role_arg=argv[1];
    const auto role=role_arg=="display" ? fleet::Role::display : fleet::Role::watch;
    const auto board=role_arg=="display" ? "cores3" : "stopwatch";
    fleet::Mac mac{};
    if (!fleet::exact_hex(argv[2],mac)) return 2;
    fleet::Record record{};
    std::string line;
    while (std::getline(std::cin,line)) {
        auto cmd=fleet::parse(line);
        auto code=cmd.op==fleet::Op::status ? fleet::Code::ok : fleet::apply(cmd,mac,role,record);
        const char *labels[]={"ok","unchanged","invalid","wrong_device","wrong_role","stale","mismatch","reused_key"};
        std::cout << "fleet v=1 board=" << board << ' ' << labels[static_cast<int>(code)]
                  << " active=" << record.active.gen << " staged=" << record.staged.gen
                  << " floor=" << record.floor << std::endl;
    }
}
